import sys, os, numpy as np
sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "monitoring"))
from fastapi import FastAPI
from pydantic import BaseModel
from observability import install_observability

app = FastAPI(title="p3-billion-vector-index")
install_observability(app, service_name="p3-billion-vector-index")

D, N = 64, 50_000  # 50k as proxy for billion-scale
_rng = np.random.default_rng(0)
_index = _rng.standard_normal((N, D)).astype(np.float32)
_index /= (np.linalg.norm(_index, axis=1, keepdims=True) + 1e-9)

class Query(BaseModel):
    vec: list[float]
    k: int = 10

@app.post("/search")
async def search(q: Query):
    qv = np.array(q.vec, dtype=np.float32)
    if qv.shape[0] != D: qv = np.resize(qv, D)
    qv /= (np.linalg.norm(qv) + 1e-9)
    s = _index @ qv
    top = np.argpartition(-s, q.k)[:q.k]
    return {"ids": top.tolist(), "scores": s[top].tolist()}

@app.get("/status")
async def status(): return {"size": int(N), "dim": int(D)}
