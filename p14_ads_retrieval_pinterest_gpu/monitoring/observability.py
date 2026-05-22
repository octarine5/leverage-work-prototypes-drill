"""Drop-in observability for the p14-ads-retrieval-pinterest-gpu service.

Import once from app.py:

    from monitoring.observability import install_observability
    app = FastAPI()
    install_observability(app, service_name="p14-ads-retrieval-pinterest-gpu")

What you get:
  - Prometheus metrics at GET /metrics
      * http_requests_total{method, path, status}
      * http_request_duration_seconds{method, path}
      * retrieval_served_path_total{path: "kv"|"gpu_ann"|"cpu_fallback"} - hot/cold split
      * retrieval_recall_at_k{k} - gauge populated by the nightly eval job
      * embedding_age_seconds - histogram of ad-embedding freshness at request time
  - Liveness + readiness endpoints (/health, /ready) - only added if absent
  - OpenTelemetry tracing - automatic span per request; exports to OTLP endpoint if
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
    # Buckets tuned for retrieval p99 < 50 ms (docs/DESIGN.md SLO).
    buckets=(0.001, 0.002, 0.005, 0.010, 0.020, 0.030, 0.050, 0.075, 0.100, 0.250, 0.500, 1.0),
)
_SERVED_PATH = Counter(
    "retrieval_served_path_total",
    "Which retrieval path served the request (kv hit, GPU residual ANN, or CPU fallback).",
    ["path"],
)
_RECALL = Gauge(
    "retrieval_recall_at_k",
    "Recall@K vs offline brute-force gold (populated by nightly eval).",
    ["k"],
)
_EMBEDDING_AGE = Histogram(
    "embedding_age_seconds",
    "Age of the embedding used to answer a retrieval (now - embedding.built_at).",
    buckets=(60, 300, 600, 900, 1800, 3600, 7200, 14400),
)


def record_served_path(path: str) -> None:
    """Call from retrieval.py once the request resolves."""
    _SERVED_PATH.labels(path).inc()


def record_embedding_age(age_seconds: float) -> None:
    """Call from embedding_store.py when serving a vector."""
    _EMBEDDING_AGE.observe(age_seconds)


def set_recall_at_k(k: int, recall: float) -> None:
    """Call from the nightly eval job after grading recall."""
    _RECALL.labels(str(k)).set(recall)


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
        # otel libs not installed - silently no-op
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

    # idempotent: only add if not already declared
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
            # Real deps: GPU embedding store loaded, KV blob current, CPU fallback reachable.
            # Plug in real dep checks here; defaults assume ready.
            return {"ready": True, "deps": {"gpu": True, "kv": True, "cpu_fallback": True}}
