"""Drop-in observability for the p17 video-LLM-batch FastAPI shim.

Mirrors the slim contract from sibling prototypes: HTTP layer metrics +
Prometheus /metrics endpoint + /health + /ready, plus moderation-domain
metrics referenced from docs/DESIGN.md (moderation_batches_total,
moderation_videos_total, inference_seconds, queue_depth).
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

SERVICE_NAME = "p17-video-llm-tiktok-batch"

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

# ---- Prometheus: moderation-domain metrics --------------------------------

MODERATION_BATCHES = Counter(
    "moderation_batches_total",
    "Batches submitted to /moderate/batch",
    ["status"],
)
MODERATION_VIDEOS = Counter(
    "moderation_videos_total",
    "Videos moderated (per-label)",
    ["label"],
)
INFERENCE_SECONDS = Histogram(
    "inference_seconds",
    "Per-video inference latency (sec)",
    buckets=(0.01, 0.025, 0.05, 0.08, 0.1, 0.15, 0.2, 0.3, 0.5, 1.0),
)
QUEUE_DEPTH = Gauge(
    "queue_depth",
    "Pending videos waiting on the Inf2 fleet",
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


# ---- Helpers the moderation runner calls -----------------------------------


def record_batch(status: str, video_count: int, per_video_latency_s: float) -> None:
    MODERATION_BATCHES.labels(status).inc()
    for _ in range(video_count):
        INFERENCE_SECONDS.observe(per_video_latency_s)


def record_label(label: str) -> None:
    MODERATION_VIDEOS.labels(label).inc()


def set_queue_depth(n: int) -> None:
    QUEUE_DEPTH.set(n)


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
