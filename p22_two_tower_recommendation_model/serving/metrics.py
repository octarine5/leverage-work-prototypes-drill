"""
Prometheus metrics shared across all serving components.

Each service exposes GET /metrics (Prometheus text format).
"""
from prometheus_client import (
    Counter, Histogram, Gauge,
    generate_latest, CONTENT_TYPE_LATEST,
)
from fastapi import Response

# ── Request counters ────────────────────────────────────────────────────────
requests_total = Counter(
    "rec_requests_total",
    "Total recommendation requests",
    ["service", "endpoint", "status"],
)

cache_hits = Counter(
    "rec_cache_hits_total",
    "Embedding cache hits",
    ["service"],
)

cache_misses = Counter(
    "rec_cache_misses_total",
    "Embedding cache misses",
    ["service"],
)

fallback_total = Counter(
    "rec_fallback_total",
    "Times the fallback ranker was activated",
    ["service", "reason"],
)

# ── Latency histograms ──────────────────────────────────────────────────────
request_latency = Histogram(
    "rec_request_latency_ms",
    "End-to-end request latency (ms)",
    ["service", "endpoint"],
    buckets=[1, 5, 10, 25, 50, 100, 250, 500, 1000],
)

triton_latency = Histogram(
    "rec_triton_latency_ms",
    "Triton inference latency (ms)",
    ["service", "model"],
    buckets=[0.5, 1, 2, 5, 10, 25, 50, 100],
)

faiss_latency = Histogram(
    "rec_faiss_latency_ms",
    "Faiss ANN search latency (ms)",
    buckets=[0.1, 0.5, 1, 2, 5, 10, 25],
)

# ── Gauges ───────────────────────────────────────────────────────────────────
index_size = Gauge(
    "rec_index_size_items",
    "Number of items in the active Faiss index",
)

active_batch_size = Gauge(
    "rec_active_batch_size",
    "Current PID-tuned batch size",
    ["service"],
)


def metrics_endpoint() -> Response:
    """FastAPI route handler: GET /metrics"""
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
