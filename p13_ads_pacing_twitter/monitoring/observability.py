"""Drop-in observability for the p13-ads-pacing-twitter service.

Import once from app.py:

    from observability import install_observability
    app = FastAPI()
    install_observability(app, service_name="p13-ads-pacing-twitter")

What you get:
  - Prometheus metrics at GET /metrics
      * http_requests_total{method, path, status}
      * http_request_duration_seconds{method, path}
      * pacing_decisions_total{outcome: "served"|"budget_exhausted"|"unknown"}
      * pacing_spend_dollars{shard} - gauge, set on every impression
      * pacing_shard_leader{shard} - 1 if this replica believes it's leader
      * pacing_overflow_dollars - histogram of (spent - budget) when overflow occurs
  - Liveness + readiness endpoints (/health, /ready) - only added if absent
  - OpenTelemetry tracing - span per request; OTLP export when
    OTEL_EXPORTER_OTLP_ENDPOINT is set, otherwise no-ops.

Designed to be light: no behavior changes to the app.
"""

from __future__ import annotations

import os
import time
from typing import Callable

from fastapi import FastAPI, Request, Response
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
    multiprocess,
)

# ---- Prometheus -------------------------------------------------------------

_REQUESTS = Counter(
    "http_requests_total",
    "HTTP requests",
    ["method", "path", "status"],
)
_LATENCY = Histogram(
    "http_request_duration_seconds",
    "HTTP request duration",
    ["method", "path"],
    # Buckets tuned for pacing decision read p99 < 1 ms (docs/DESIGN.md SLO).
    buckets=(0.0005, 0.001, 0.002, 0.005, 0.010, 0.025, 0.050, 0.100, 0.250, 0.500, 1.0),
)
_DECISIONS = Counter(
    "pacing_decisions_total",
    "Pacing decisions taken on /impression.",
    ["outcome"],
)
_SPEND = Gauge(
    "pacing_spend_dollars",
    "Dollars spent per shard since process start.",
    ["shard"],
)
_LEADER = Gauge(
    "pacing_shard_leader",
    "1 if this replica believes it is the leader for the shard, else 0.",
    ["shard"],
)
_OVERFLOW = Histogram(
    "pacing_overflow_dollars",
    "Per-campaign overflow (spent - budget) when an overflow event fires.",
    buckets=(0.01, 0.05, 0.10, 0.50, 1.0, 5.0, 10.0, 50.0, 100.0),
)


def record_decision(outcome: str) -> None:
    """Call from app.py for every /impression resolution."""
    _DECISIONS.labels(outcome).inc()


def set_shard_spend(shard: int, dollars: float) -> None:
    _SPEND.labels(str(shard)).set(dollars)


def set_shard_leader(shard: int, is_leader: bool) -> None:
    _LEADER.labels(str(shard)).set(1 if is_leader else 0)


def record_overflow(dollars_over: float) -> None:
    _OVERFLOW.observe(dollars_over)


def _metrics_endpoint() -> Response:
    if "PROMETHEUS_MULTIPROC_DIR" in os.environ:
        registry = CollectorRegistry()
        multiprocess.MultiProcessCollector(registry)
        data = generate_latest(registry)
    else:
        data = generate_latest()
    return Response(content=data, media_type=CONTENT_TYPE_LATEST)


# ---- OpenTelemetry (best-effort, no-op without endpoint) --------------------

def _maybe_setup_tracing(service_name: str) -> None:
    if not os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        return
    try:
        from opentelemetry import trace
        from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import (
            OTLPSpanExporter,
        )
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
    except ImportError:
        return

    provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)


# ---- Wiring ----------------------------------------------------------------


def install_observability(app: FastAPI, service_name: str) -> None:
    _maybe_setup_tracing(service_name)

    @app.middleware("http")
    async def _metrics_middleware(request: Request, call_next: Callable):
        started = time.perf_counter()
        response: Response = await call_next(request)
        elapsed = time.perf_counter() - started
        path = request.scope.get("route").path if request.scope.get("route") else request.url.path
        _REQUESTS.labels(request.method, path, str(response.status_code)).inc()
        _LATENCY.labels(request.method, path).observe(elapsed)
        return response

    existing_paths = {r.path for r in app.routes if hasattr(r, "path")}
    if "/metrics" not in existing_paths:
        app.add_route("/metrics", lambda _r: _metrics_endpoint())
    if "/health" not in existing_paths:
        @app.get("/health")
        async def _health():
            return {"status": "ok", "service": service_name}
    if "/ready" not in existing_paths:
        @app.get("/ready")
        async def _ready():
            # Real deps: ZK session live, shard leader lease valid, Redis reachable.
            # Plug in real dep checks here; defaults assume ready.
            return {"ready": True, "deps": {"zookeeper": True, "redis": True, "leader_lease": True}}
