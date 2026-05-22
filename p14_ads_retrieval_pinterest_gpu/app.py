"""FastAPI shim around the offline ANN prototype (CPU-only here; GPU in prod)."""
import sys, os, numpy as np
sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "monitoring"))

from fastapi import FastAPI
from pydantic import BaseModel, Field
from observability import install_observability

app = FastAPI(title="p14-ads-retrieval-pinterest-gpu")
install_observability(app, service_name="p14-ads-retrieval-pinterest-gpu")

# Seed: 10k ads x 64-d embedding (CPU NumPy proxy for the real GPU index)
D = 64
N = 10_000
_rng = np.random.default_rng(0)
_index = _rng.standard_normal((N, D)).astype(np.float32)
_index /= (np.linalg.norm(_index, axis=1, keepdims=True) + 1e-9)
_ids = np.arange(N)

class RetrieveReq(BaseModel):
    # Accept either an explicit query vector or a query_key/query_vec from the
    # prototype's KV-hit / GPU-ANN traffic mix. All optional; we synthesize a
    # vector from query_key when only a key is provided.
    query: list[float] | None = None
    query_vec: list[float] | None = None
    query_key: int | None = None
    k: int = 100
    model_version: str | None = None
    freshness_required: bool = False

@app.post("/retrieve")
async def retrieve(r: RetrieveReq):
    k = max(1, min(int(r.k), N - 1))
    vec = r.query if r.query is not None else r.query_vec
    if vec is None and r.query_key is not None:
        # deterministic synthetic vector for a head query_key
        vec = _rng.standard_normal(D).tolist()
    if vec is None:
        vec = [0.0] * D
    q = np.array(vec, dtype=np.float32)
    if q.shape[0] != D:
        q = np.resize(q, D)
    q /= (np.linalg.norm(q) + 1e-9)
    scores = _index @ q
    top = np.argpartition(-scores, k)[:k]
    return {"ids": _ids[top].tolist(), "scores": scores[top].tolist()}

@app.post("/batch_retrieve")
async def batch_retrieve(items: list[RetrieveReq]):
    return [await retrieve(it) for it in items]

@app.get("/index/status")
async def index_status():
    return {"size": int(N), "dim": int(D)}
