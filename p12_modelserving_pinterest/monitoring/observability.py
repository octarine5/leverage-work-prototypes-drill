"""Drop-in observability for the p1-pull-based-index FastAPI shim.

Import once from kafka_pull_ingestion_demo.py (or src/p1_pull_based_index/app.py):

    from monitoring.observability import install_observability, INDEX_UPDATES, \
        INDEX_UPDATE_DURATION, FRESHNESS_LAG, INDEX_FAILURES
    app = FastAPI()
    install_observability(app, service_name="p1-pull-based-index")

What you get:
  - Prometheus metrics at GET /metrics. In addition to standard HTTP metrics, this
    module exposes the pull-based-index domain metrics referenced from
    docs/DESIGN.md and monitoring/grafana/dashboard.json:

        index_updates_total{op="upsert", applied="true|false"}  # Counter
        index_updates_failed_total{reason}                        # Counter
        index_update_duration_seconds                             # Histogram (s)
        freshness_lag_seconds                                     # Histogram (s, produced→indexed)
        ingest_queue_depth{writer}                                # Gauge
        ingest_queue_max{writer}                                  # Gauge
        kafka_consumer_lag_records{partition}                     # Gauge
        consumer_offset_max{partition}                            # Gauge
        batch_start_pointer{partition}                            # Gauge

  - Liveness + readiness endpoints (/health, /ready) — only added if absent.
  - OpenTelemetry tracing — automatic span per request; exports to OTLP endpoint if
    OTEL_EXPORTER_OTLP_ENDPOINT is set, otherwise no-ops.

Designed to be light: ~200 lines, no behavior changes to the engine.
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

SERVICE_NAME = "p1-pull-based-index"

# ---- Prometheus: HTTP layer ------------------------------------------------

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

# ---- Prometheus: pull-based-index domain metrics ---------------------------
# These names are the contract referenced in docs/DESIGN.md SLO table and in
# monitoring/grafana/dashboard.json. Do not rename without updating both.

INDEX_UPDATES = Counter(
    "index_updates_total",
    "Index upsert outcomes (applied=true means version newer than current)",
    ["applied"],
)
INDEX_FAILURES = Counter(
    "index_updates_failed_total",
    "Index updates that errored (deserialization, version conflict treated as error, etc.)",
    ["reason"],
)
INDEX_UPDATE_DURATION = Histogram(
    "index_update_duration_seconds",
    "Wall-clock from writer-loop dequeue to InMemoryIndex.upsert return",
    buckets=(0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0),
)
FRESHNESS_LAG = Histogram(
    "freshness_lag_seconds",
    "End-to-end lag: produced_ts (from event payload) to indexed time",
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60),
)
INGEST_QUEUE_DEPTH = Gauge(
    "ingest_queue_depth",
    "Current depth of the per-writer bounded queue",
    ["writer"],
)
INGEST_QUEUE_MAX = Gauge(
    "ingest_queue_max",
    "Configured maxsize of the per-writer bounded queue",
    ["writer"],
)
KAFKA_CONSUMER_LAG = Gauge(
    "kafka_consumer_lag_records",
    "Records between log-end-offset and committed offset, per partition",
    ["partition"],
)
CONSUMER_OFFSET_MAX = Gauge(
    "consumer_offset_max",
    "Maximum offset consumed (not yet necessarily applied), per partition",
    ["partition"],
)
BATCH_START_POINTER = Gauge(
    "batch_start_pointer",
    "Safe checkpoint = min(processed offset across writers) — ADR-003",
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
        # otel libs not installed — silently no-op
        return

    provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)


# ---- Helpers the engine code calls on the hot path -------------------------


def record_index_update(applied: bool, duration_s: float, lag_s: float) -> None:
    """Call once per writer-thread upsert. Cheap; safe to call ~50k times/s."""
    INDEX_UPDATES.labels(applied=str(applied).lower()).inc()
    INDEX_UPDATE_DURATION.observe(duration_s)
    if lag_s >= 0:
        FRESHNESS_LAG.observe(lag_s)


def record_index_failure(reason: str) -> None:
    INDEX_FAILURES.labels(reason=reason).inc()


def update_queue_metrics(writer: int, depth: int, max_size: int) -> None:
    INGEST_QUEUE_DEPTH.labels(writer=str(writer)).set(depth)
    INGEST_QUEUE_MAX.labels(writer=str(writer)).set(max_size)


def update_kafka_metrics(
    partition: int,
    consumer_offset_max: int,
    batch_start_pointer: int,
    lag_records: int,
) -> None:
    CONSUMER_OFFSET_MAX.labels(partition=str(partition)).set(consumer_offset_max)
    BATCH_START_POINTER.labels(partition=str(partition)).set(batch_start_pointer)
    KAFKA_CONSUMER_LAG.labels(partition=str(partition)).set(lag_records)


# ---- Wiring ----------------------------------------------------------------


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
            # The real /ready in app.py replaces this — but until then, default
            # to ready=True so /health works during unit tests.
            return {"ready": True, "deps": {}}
