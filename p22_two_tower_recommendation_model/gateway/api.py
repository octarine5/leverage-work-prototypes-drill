"""
Recommendation Gateway — single entry point for clients.

Orchestrates the full pipeline:
  1. Resolve user features from Feature Store (Redis)     ← no client-side feature passing
  2. Two-Tower retrieval (top-500 candidates via Faiss)
  3. Fetch item features for candidates from Feature Store
  4. DLRM re-ranking (top-K final result)
  5. Graceful degradation if DLRM is down (return Two-Tower scores)
  6. Log impression to Kafka (feedback loop)

Start:
    uvicorn gateway.api:app --host 0.0.0.0 --port 8080

Endpoints:
    POST /recommend     — full pipeline (retrieval + ranking)
    POST /click         — log a click event (closes feedback loop)
    GET  /health        — liveness of all downstream services
    GET  /metrics       — Prometheus metrics
"""
from __future__ import annotations

import logging
import os
import time
import uuid
from typing import List, Optional

import httpx
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from serving.feature_store import FeatureStore
from serving.feedback import FeedbackProducer
from serving.metrics import (
    requests_total,
    request_latency,
    fallback_total,
    metrics_endpoint,
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

TWO_TOWER_URL = os.environ.get("TWO_TOWER_URL", "http://localhost:8000")
DLRM_URL      = os.environ.get("DLRM_URL",      "http://localhost:8001")
RETRIEVAL_K   = int(os.environ.get("RETRIEVAL_K", "500"))

app = FastAPI(title="Recommendation Gateway", version="1.0")

_feature_store = FeatureStore()
_feedback      = FeedbackProducer()
_http_client: httpx.AsyncClient | None = None


@app.on_event("startup")
async def startup():
    global _http_client
    _http_client = httpx.AsyncClient(timeout=10.0)


@app.on_event("shutdown")
async def shutdown():
    if _http_client:
        await _http_client.aclose()


# ── Request / Response models ───────────────────────────────────────────────

class RecommendRequest(BaseModel):
    user_id: int = Field(..., ge=0, description="User ID; features fetched from feature store")
    top_k:   int = Field(10, ge=1, le=100)
    # Optional overrides (e.g. for new users not yet in feature store)
    age_bucket: Optional[int] = Field(None, ge=0, le=6)
    gender:     Optional[int] = Field(None, ge=0, le=1)
    country:    Optional[int] = Field(None, ge=0, le=49)


class RecommendResponse(BaseModel):
    request_id:  str
    user_id:     int
    item_ids:    List[int]
    scores:      List[float]
    retrieval_k: int
    cache_hit:   bool
    latency_ms:  float


class ClickEvent(BaseModel):
    request_id: str
    user_id:    int
    item_id:    int


# ── Endpoints ───────────────────────────────────────────────────────────────

@app.get("/health")
async def health():
    tt_ok = dlrm_ok = fs_ok = False
    try:
        r = await _http_client.get(f"{TWO_TOWER_URL}/health")
        tt_ok = r.status_code == 200
    except Exception:
        pass
    try:
        r = await _http_client.get(f"{DLRM_URL}/health")
        dlrm_ok = r.status_code == 200
    except Exception:
        pass
    fs_ok = _feature_store.ping()

    status = "ok" if (tt_ok and dlrm_ok and fs_ok) else "degraded"
    return {
        "status":        status,
        "two_tower":     tt_ok,
        "dlrm":          dlrm_ok,
        "feature_store": fs_ok,
    }


@app.get("/metrics")
async def metrics():
    return metrics_endpoint()


@app.post("/recommend", response_model=RecommendResponse)
async def recommend(req: RecommendRequest):
    t0         = time.perf_counter()
    request_id = str(uuid.uuid4())

    # 1. Resolve user features (feature store first, request override second)
    user_feats  = _feature_store.get_user(req.user_id) or {}
    age_bucket  = req.age_bucket if req.age_bucket is not None else user_feats.get("age_bucket", 0)
    gender      = req.gender     if req.gender     is not None else user_feats.get("gender", 0)
    country     = req.country    if req.country    is not None else user_feats.get("country", 0)

    # 2. Two-Tower retrieval
    try:
        tt_resp = await _http_client.post(
            f"{TWO_TOWER_URL}/recommend",
            json={
                "user_id":    req.user_id,
                "age_bucket": age_bucket,
                "gender":     gender,
                "country":    country,
                "top_k":      RETRIEVAL_K,
            },
        )
        tt_resp.raise_for_status()
        tt_data    = tt_resp.json()
        candidates = tt_data["item_ids"]
        cache_hit  = tt_data.get("cache_hit", False)
    except Exception as exc:
        logger.error("Two-Tower retrieval failed: %s", exc)
        fallback_total.labels(service="gateway", reason="two_tower_error").inc()
        requests_total.labels(service="gateway", endpoint="recommend", status="error").inc()
        raise HTTPException(status_code=503, detail="Retrieval service unavailable")

    if not candidates:
        raise HTTPException(status_code=404, detail="No candidates retrieved")

    # 3. Fetch item features for all candidates from the feature store
    items = []
    for item_id in candidates:
        feat = _feature_store.get_item(item_id) or {}
        items.append({
            "item_id":      item_id,
            "category":     feat.get("category", 0),
            "brand_id":     feat.get("brand_id", 0),
            "price_bucket": feat.get("price_bucket", 0),
        })

    # 4. DLRM re-ranking (graceful degradation on failure)
    final_ids    = candidates[: req.top_k]
    final_scores = tt_data["scores"][: req.top_k]

    try:
        dlrm_resp = await _http_client.post(
            f"{DLRM_URL}/rank",
            json={
                "user": {
                    "user_id":    req.user_id,
                    "age_bucket": age_bucket,
                    "gender":     gender,
                    "country":    country,
                },
                "items": items,
                "top_k": req.top_k,
            },
        )
        dlrm_resp.raise_for_status()
        dlrm_data    = dlrm_resp.json()
        final_ids    = dlrm_data["item_ids"]
        final_scores = dlrm_data["scores"]
    except Exception as exc:
        logger.warning("DLRM ranking failed (%s); returning Two-Tower scores", exc)
        fallback_total.labels(service="gateway", reason="dlrm_error").inc()

    # 5. Log impression → Kafka (or file fallback)
    latency_ms = (time.perf_counter() - t0) * 1000
    _feedback.log_impression(
        request_id, req.user_id, final_ids, final_scores, latency_ms=latency_ms
    )

    request_latency.labels(service="gateway", endpoint="recommend").observe(latency_ms)
    requests_total.labels(service="gateway", endpoint="recommend", status="ok").inc()

    return RecommendResponse(
        request_id  = request_id,
        user_id     = req.user_id,
        item_ids    = final_ids,
        scores      = final_scores,
        retrieval_k = len(candidates),
        cache_hit   = cache_hit,
        latency_ms  = latency_ms,
    )


@app.post("/click")
async def click(event: ClickEvent):
    """Client calls this when a user clicks a recommended item."""
    _feedback.log_click(event.request_id, event.user_id, event.item_id)
    return {"status": "ok"}
