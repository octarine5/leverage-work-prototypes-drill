"""Drop-in observability for the p2-stream-data-freshness FastAPI shim.

Import once from app.py:

    from observability import install_observability
    app = FastAPI()
    install_observability(app, service_name="p2-stream-data-freshness")

What you get:
  - Prometheus metrics at GET /metrics (HTTP layer + streaming-domain metrics).
  - Liveness + readiness endpoints (/health, /ready) — only added if absent.
  - OpenTelemetry tracing (no-op unless OTEL_EXPORTER_OTLP_ENDPOINT is set).

Domain metrics intentionally mirror the names referenced in docs/DESIGN.md so
PERFORMANCE.md / Grafana dashboards keep a stable contract:

    data_freshness_seconds                # Histogram, source->queryable lag
    events_ingested_total                 # Counter
    compaction_runs_total                 # Counter
    compaction_files_collapsed            # Histogram (files merged per run)
    ingest_queue_depth                    # Gauge
    partition_lag_events{partition}       # Gauge (sim of Kafka lag)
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

SERVICE_NAME = "p2-stream-data-freshness"

# ---- HTTP layer ------------------------------------------------------------
_REQUESTS = Counter(
    "http_requests_total",
    "HTTP requests",
    ["method", "path", "status"],
)
_LATENCY = Histogram(
    "http_request_duration_seconds",
    "HTTP request duration",
    ["method", "path"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
)

# ---- Streaming domain metrics ---------------------------------------------
DATA_FRESHNESS = Histogram(
    "data_freshness_seconds",
    "End-to-end lag from event ingest_ts to /freshness observation",
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 300),
)
EVENTS_INGESTED = Counter(
    "events_ingested_total",
    "Events accepted by /events (post-validation)",
)
COMPACTION_RUNS = Counter(
    "compaction_runs_total",
    "Compaction invocations (record vs rowgroup mode)",
    ["mode"],
)
COMPACTION_COLLAPSED = Histogram(
    "compaction_files_collapsed",
    "Number of small files merged per compaction run",
    buckets=(1, 5, 10, 25, 50, 100, 250, 500, 1000),
)
INGEST_QUEUE_DEPTH = Gauge(
    "ingest_queue_depth",
    "Current in-memory event buffer depth",
)
PARTITION_LAG = Gauge(
    "partition_lag_events",
    "Simulated per-partition Kafka lag (records)",
    ["partition"],
)


def _metrics_endpoint() -> Response:
    if "PROMETHEUS_MULTIPROC_DIR" in os.environ:
        registry = CollectorRegistry()
        multiprocess.MultiProcessCollector(registry)
        data = generate_latest(registry)
    else:
        data = generate_latest()
    return Response(content=data, media_type=CONTENT_TYPE_LATEST)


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


def install_observability(app: FastAPI, service_name: str = SERVICE_NAME) -> None:
    _maybe_setup_tracing(service_name)

    @app.middleware("http")
    async def _metrics_middleware(request: Request, call_next: Callable):
        started = time.perf_counter()
        response: Response = await call_next(request)
        elapsed = time.perf_counter() - started
        path = (
            request.scope.get("route").path
            if request.scope.get("route")
            else request.url.path
        )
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
            return {"ready": True, "deps": {}}
