"""FastAPI gateway for the Michelangelo-style ML platform prototype.

Thin façade in front of an in-memory model registry + feature store stub.
Real Michelangelo splits these into independent services (model repo,
Cassandra feature store, multi-tenant serving container); the shapes here
mirror those interfaces so the design doc can point at runnable code.
"""

import sys
import os

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "monitoring"))

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from observability import install_observability

app = FastAPI(title="p8-ml-platform-large-scale")
install_observability(app, service_name="p8-ml-platform-large-scale")

# Toy model registry — production: backed by Postgres + artifact store (S3/HDFS),
# keyed by UUID with tag aliases for safe rollout (canary -> stable).
_models = {
    "ctr": {"version": "v1", "accuracy": 0.78},
    "cvr": {"version": "v1", "accuracy": 0.70},
    "rec": {"version": "v2", "accuracy": 0.81},
}

# Toy feature store — production: Cassandra KV (online) + Hive (offline), with
# the same DSL compiled both sides for train/serve parity.
_features = {
    f"u{i}": {"age": 20 + i % 50, "country": "US" if i % 2 else "IN"}
    for i in range(1000)
}


class PredictReq(BaseModel):
    model_id: str
    user_id: str


@app.post("/predict")
async def predict(r: PredictReq):
    if r.model_id not in _models:
        raise HTTPException(404, "model not found")
    feats = _features.get(r.user_id, {})
    # Deterministic score stand-in. Real path: feature vector -> Triton / xgboost
    # / tf-serving inside the multi-tenant serving container.
    score = (hash((r.model_id, r.user_id)) % 1000) / 1000.0
    return {
        "model": r.model_id,
        "version": _models[r.model_id]["version"],
        "score": score,
        "features": feats,
    }


@app.get("/models")
async def list_models():
    return _models


@app.get("/features/{user_id}")
async def get_features(user_id: str):
    return _features.get(user_id, {"error": "no features"})


@app.get("/status")
async def status():
    return {"models": len(_models), "feature_users": len(_features)}
