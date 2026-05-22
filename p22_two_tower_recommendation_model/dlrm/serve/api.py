"""
DLRM re-ranker API  (FastAPI + Triton + adaptive batching + metrics)

Use as second stage after Two-Tower retrieval:
  - Accepts up to 500 candidate items per request
  - Scores all (user, item) pairs via Triton in PID-tuned batch chunks
  - Triton call runs in thread pool (non-blocking async)

Start (after Triton is running):
    uvicorn dlrm.serve.api:app --host 0.0.0.0 --port 8001

Endpoints:
    POST /rank     — rank candidate list for one user → top-K
    POST /score    — score arbitrary (user, item) pairs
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

import numpy as np
import tritonclient.http as triton_http
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from serving.batch_scheduler import BatchScheduler
from serving.metrics import (
    active_batch_size, request_latency, requests_total,
    triton_latency, fallback_total, metrics_endpoint,
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

TRITON_URL    = os.environ.get("TRITON_URL", "localhost:8500")
MODEL_NAME    = "dlrm"
TARGET_P95_MS = float(os.environ.get("DLRM_TARGET_P95_MS", "50.0"))

_executor  = ThreadPoolExecutor(max_workers=int(os.environ.get("TRITON_THREADS", "8")))
_scheduler = BatchScheduler(target_latency_ms=TARGET_P95_MS, min_batch=1, max_batch=512)

try:
    _triton = triton_http.InferenceServerClient(url=TRITON_URL)
except Exception as exc:
    logger.warning("Triton not reachable at startup: %s", exc)
    _triton = None

app = FastAPI(title="DLRM Re-ranker API", version="3.0")


# ── Request / Response models ─────────────────────────────────────────────────

class UserFeatures(BaseModel):
    user_id:    int = Field(..., ge=0)
    age_bucket: int = Field(..., ge=0, le=6)
    gender:     int = Field(..., ge=0, le=1)
    country:    int = Field(..., ge=0, le=49)


class ItemFeatures(BaseModel):
    item_id:      int = Field(..., ge=0)
    category:     int = Field(..., ge=0)
    brand_id:     int = Field(..., ge=0)
    price_bucket: int = Field(..., ge=0, le=4)


class RankRequest(BaseModel):
    user:  UserFeatures
    items: List[ItemFeatures]
    top_k: int = Field(10, ge=1, le=500)


class RankResponse(BaseModel):
    item_ids:   List[int]
    scores:     List[float]
    latency_ms: float
    batch_size: int


class ScoreRequest(BaseModel):
    """Each element: [user_id, item_id, category, brand_id, age_bucket, gender, country, price_bucket]"""
    pairs: List[List[int]]


# ── Triton inference ──────────────────────────────────────────────────────────

def _triton_infer_sync(
    user_ids, item_ids, categories, brand_ids,
    age_buckets, genders, countries, price_buckets,
) -> np.ndarray:
    def _inp(name, vals):
        arr = np.array(vals, dtype=np.int64)
        t   = triton_http.InferInput(name, list(arr.shape), "INT64")
        t.set_data_from_numpy(arr)
        return t

    inputs = [
        _inp("user_id",      user_ids),
        _inp("item_id",      item_ids),
        _inp("category",     categories),
        _inp("brand_id",     brand_ids),
        _inp("age_bucket",   age_buckets),
        _inp("gender",       genders),
        _inp("country",      countries),
        _inp("price_bucket", price_buckets),
    ]
    t0     = time.perf_counter()
    result = _triton.infer(
        MODEL_NAME, inputs,
        outputs=[triton_http.InferRequestedOutput("logit")],
    )
    elapsed = (time.perf_counter() - t0) * 1000
    triton_latency.labels(service="dlrm", model=MODEL_NAME).observe(elapsed)
    _scheduler.record(elapsed)
    active_batch_size.labels(service="dlrm").set(_scheduler.get_batch_size())

    logits = result.as_numpy("logit")          # (B,)
    return 1.0 / (1.0 + np.exp(-logits))       # sigmoid → probabilities


async def _infer_async(*args) -> np.ndarray:
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(_executor, _triton_infer_sync, *args)


# ── Endpoints ─────────────────────────────────────────────────────────────────

@app.get("/health")
def health():
    triton_live = False
    if _triton is not None:
        try:
            triton_live = _triton.is_server_live()
        except Exception:
            pass
    return {
        "status":      "ok",
        "triton_live": triton_live,
        "model":       MODEL_NAME,
        "batch_size":  _scheduler.get_batch_size(),
    }


@app.get("/metrics")
def metrics():
    return metrics_endpoint()


@app.post("/rank", response_model=RankResponse)
async def rank(req: RankRequest):
    t0 = time.perf_counter()
    u  = req.user
    n  = len(req.items)

    if n == 0:
        raise HTTPException(status_code=400, detail="items list is empty")
    if _triton is None:
        fallback_total.labels(service="dlrm", reason="no_triton").inc()
        raise HTTPException(status_code=503, detail="Triton unavailable")

    # Score all candidates in PID-sized batch chunks
    batch_size = _scheduler.get_batch_size()
    all_probs: list = []

    for start in range(0, n, batch_size):
        chunk = req.items[start: start + batch_size]
        probs = await _infer_async(
            [u.user_id]    * len(chunk),
            [it.item_id      for it in chunk],
            [it.category     for it in chunk],
            [it.brand_id     for it in chunk],
            [u.age_bucket]  * len(chunk),
            [u.gender]      * len(chunk),
            [u.country]     * len(chunk),
            [it.price_bucket for it in chunk],
        )
        all_probs.extend(probs.tolist())

    probs_arr = np.array(all_probs)
    order     = np.argsort(-probs_arr)[: req.top_k]
    item_ids  = [req.items[i].item_id for i in order]
    scores    = [float(probs_arr[i])  for i in order]

    latency_ms = (time.perf_counter() - t0) * 1000
    request_latency.labels(service="dlrm", endpoint="rank").observe(latency_ms)
    requests_total.labels(service="dlrm", endpoint="rank", status="ok").inc()

    return RankResponse(
        item_ids=item_ids, scores=scores,
        latency_ms=latency_ms, batch_size=batch_size,
    )


@app.post("/score")
async def score_pairs(req: ScoreRequest):
    t0    = time.perf_counter()
    pairs = np.array(req.pairs, dtype=np.int64)
    if pairs.ndim != 2 or pairs.shape[1] != 8:
        raise HTTPException(status_code=400, detail="Each pair must have exactly 8 integers")
    if _triton is None:
        raise HTTPException(status_code=503, detail="Triton unavailable")

    probs = await _infer_async(
        pairs[:, 0], pairs[:, 1], pairs[:, 2], pairs[:, 3],
        pairs[:, 4], pairs[:, 5], pairs[:, 6], pairs[:, 7],
    )

    latency_ms = (time.perf_counter() - t0) * 1000
    requests_total.labels(service="dlrm", endpoint="score", status="ok").inc()
    return {"scores": probs.tolist(), "latency_ms": latency_ms}
