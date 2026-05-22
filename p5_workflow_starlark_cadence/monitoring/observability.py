"""Drop-in observability for the p5-workflow-starlark-cadence FastAPI shim.

Mirrors the slim contract from sibling prototypes: HTTP layer metrics +
Prometheus /metrics endpoint + /health + /ready, plus workflow-domain
metrics referenced from docs/DESIGN.md (workflow_starts_total,
workflow_replay_drift_total, history_event_count).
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

SERVICE_NAME = "p5-workflow-starlark-cadence"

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

# ---- Prometheus: workflow-domain metrics -----------------------------------

WORKFLOW_STARTS = Counter(
    "workflow_starts_total",
    "Workflows started (state machine entered 'running')",
    ["def"],
)
WORKFLOW_STEPS = Counter(
    "workflow_steps_total",
    "Step events appended to a workflow history",
    ["event"],
)
WORKFLOW_REPLAY_DRIFT = Counter(
    "workflow_replay_drift_total",
    "History divergence detected on replay (must be zero)",
    ["reason"],
)
HISTORY_EVENT_COUNT = Histogram(
    "workflow_history_event_count",
    "Distribution of history length per terminal workflow",
    buckets=(1, 2, 5, 10, 25, 50, 100, 250, 500),
)
WORKFLOWS_RUNNING = Gauge(
    "workflows_running",
    "Workflows currently in 'running' state",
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
        return

    provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)


# ---- Helpers the workflow runner calls -------------------------------------


def record_workflow_start(def_name: str) -> None:
    WORKFLOW_STARTS.labels(def_name=def_name).inc() if False else WORKFLOW_STARTS.labels(def_name).inc()


def record_workflow_step(event_name: str) -> None:
    WORKFLOW_STEPS.labels(event_name).inc()


def record_replay_drift(reason: str) -> None:
    WORKFLOW_REPLAY_DRIFT.labels(reason).inc()


def record_history_length(n: int) -> None:
    HISTORY_EVENT_COUNT.observe(n)


def set_running_count(n: int) -> None:
    WORKFLOWS_RUNNING.set(n)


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
