"""
Two-Tower serving API  (FastAPI + Triton + Redis cache + fallback)

Request path:
  POST /recommend
    1. Check Redis embedding cache → cache hit: skip Triton
    2. Cache miss → Triton user-tower inference (async thread pool)
    3. Store result in cache (TTL 5 min)
    4. Faiss ANN search via IndexManager (hot-swap safe)
    5. Fallback to FallbackRanker if Triton is down

Start (after Triton and Redis are running):
    uvicorn two_tower.serve.api:app --host 0.0.0.0 --port 8000

Endpoints:
    POST /recommend
    GET  /health
    GET  /metrics
"""
from __future__ import annotations

import asyncio
import logging
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import List

import faiss
import numpy as np
import tritonclient.http as triton_http
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from serving.cache import EmbeddingCache
from serving.fallback import FallbackRanker
from serving.index_manager import IndexManager
from serving.metrics import (
    cache_hits, cache_misses, fallback_total,
    faiss_latency, triton_latency, request_latency,
    requests_total, index_size, metrics_endpoint,
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# ── Config ───────────────────────────────────────────────────────────────────

ARTIFACT_DIR = Path(os.environ.get("ARTIFACT_DIR", "artifacts/two_tower"))
TRITON_URL   = os.environ.get("TRITON_URL", "localhost:8500")
MODEL_NAME   = "user_tower"

# ── Startup: load shared resources ───────────────────────────────────────────

_cache    = EmbeddingCache()
_fallback = FallbackRanker()
_executor = ThreadPoolExecutor(max_workers=int(os.environ.get("TRITON_THREADS", "8")))

try:
    _triton    = triton_http.InferenceServerClient(url=TRITON_URL)
    _triton_ok = _triton.is_server_live()
except Exception as exc:
    logger.warning("Triton not reachable at startup (%s); fallback active", exc)
    _triton    = None
    _triton_ok = False

try:
    _index_mgr = IndexManager(
        str(ARTIFACT_DIR / "item_index.faiss"),
        str(ARTIFACT_DIR / "item_ids.npy"),
        poll_interval_s=int(os.environ.get("INDEX_POLL_S", "60")),
    )
    index_size.set(_index_mgr.ntotal)
except Exception as exc:
    logger.error("Failed to load Faiss index: %s", exc)
    raise

# ── FastAPI ──────────────────────────────────────────────────────────────────

app = FastAPI(title="Two-Tower Recommendation API", version="3.0")


class RecommendRequest(BaseModel):
    user_id:    int = Field(..., ge=0)
    age_bucket: int = Field(..., ge=0, le=6)
    gender:     int = Field(..., ge=0, le=1)
    country:    int = Field(..., ge=0, le=49)
    top_k:      int = Field(10, ge=1, le=1000)


class RecommendResponse(BaseModel):
    item_ids:   List[int]
    scores:     List[float]
    cache_hit:  bool
    latency_ms: float


# ── Internal helpers ─────────────────────────────────────────────────────────

def _triton_infer_sync(
    user_id: int, age_bucket: int, gender: int, country: int
) -> np.ndarray:
    """Synchronous Triton call — run inside executor to avoid blocking event loop."""
    def _inp(name, val):
        t = triton_http.InferInput(name, [1], "INT64")
        t.set_data_from_numpy(np.array([val], dtype=np.int64))
        return t

    inputs = [
        _inp("user_id",    user_id),
        _inp("age_bucket", age_bucket),
        _inp("gender",     gender),
        _inp("country",    country),
    ]
    t0     = time.perf_counter()
    result = _triton.infer(
        MODEL_NAME, inputs,
        outputs=[triton_http.InferRequestedOutput("user_emb")],
    )
    triton_latency.labels(service="two_tower", model=MODEL_NAME).observe(
        (time.perf_counter() - t0) * 1000
    )
    return result.as_numpy("user_emb").astype(np.float32)  # (1, D)


async def _get_user_embedding(req: RecommendRequest):
    """
    Returns (user_emb, cache_hit) or (None, False) if fully unavailable.
    Order: cache → Triton → fallback signal.
    """
    # 1. Cache lookup
    cached = _cache.get(req.user_id)
    if cached is not None:
        cache_hits.labels(service="two_tower").inc()
        return cached.reshape(1, -1), True

    cache_misses.labels(service="two_tower").inc()

    # 2. Triton inference (thread pool keeps event loop unblocked)
    if _triton is not None:
        try:
            loop = asyncio.get_event_loop()
            emb  = await loop.run_in_executor(
                _executor,
                _triton_infer_sync,
                req.user_id, req.age_bucket, req.gender, req.country,
            )
            faiss.normalize_L2(emb)
            _cache.set(req.user_id, emb.squeeze())
            return emb, False
        except Exception as exc:
            logger.warning("Triton inference failed (%s); using fallback", exc)
            fallback_total.labels(service="two_tower", reason="triton_error").inc()

    # 3. Signal caller to use fallback
    fallback_total.labels(service="two_tower", reason="no_triton").inc()
    return None, False


# ── Endpoints ────────────────────────────────────────────────────────────────

@app.get("/health")
def health():
    triton_live = False
    if _triton is not None:
        try:
            triton_live = _triton.is_server_live()
        except Exception:
            pass
    return {
        "status":       "ok",
        "triton_live":  triton_live,
        "cache_alive":  _cache.ping(),
        "index_size":   _index_mgr.ntotal,
        "fallback_rdy": _fallback.available,
    }


@app.get("/metrics")
def metrics():
    return metrics_endpoint()


@app.post("/recommend", response_model=RecommendResponse)
async def recommend(req: RecommendRequest):
    t0 = time.perf_counter()

    user_emb, cache_hit = await _get_user_embedding(req)

    if user_emb is None:
        # Pure fallback: pre-computed dot product, no Triton needed
        item_ids, scores = _fallback.cold_start_rank(req.top_k)
        latency_ms = (time.perf_counter() - t0) * 1000
        requests_total.labels(
            service="two_tower", endpoint="recommend", status="fallback"
        ).inc()
        return RecommendResponse(
            item_ids=item_ids, scores=scores,
            cache_hit=False, latency_ms=latency_ms,
        )

    # Faiss ANN search (hot-swap safe via IndexManager)
    t_faiss = time.perf_counter()
    scores_arr, ids_arr = _index_mgr.search(user_emb, req.top_k)
    faiss_latency.observe((time.perf_counter() - t_faiss) * 1000)

    valid    = ids_arr >= 0
    item_ids = ids_arr[valid].tolist()
    scores   = [float(s) for s, v in zip(scores_arr, valid) if v]

    latency_ms = (time.perf_counter() - t0) * 1000
    request_latency.labels(service="two_tower", endpoint="recommend").observe(latency_ms)
    requests_total.labels(
        service="two_tower", endpoint="recommend", status="ok"
    ).inc()

    return RecommendResponse(
        item_ids=item_ids, scores=scores,
        cache_hit=cache_hit, latency_ms=latency_ms,
    )
