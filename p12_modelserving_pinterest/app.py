import sys, os, numpy as np
sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "monitoring"))
from fastapi import FastAPI
from pydantic import BaseModel
from observability import install_observability

app = FastAPI(title="p12-modelserving-pinterest")
install_observability(app, service_name="p12-modelserving-pinterest")

D, N = 128, 10000
_rng = np.random.default_rng(0)
_emb_tables = {"user": _rng.standard_normal((N, D)).astype(np.float32),
               "pin": _rng.standard_normal((N, D)).astype(np.float32),
               "board": _rng.standard_normal((N, D)).astype(np.float32)}

class ScoreReq(BaseModel):
    user_id: int
    pin_ids: list[int]

@app.post("/score")
async def score(r: ScoreReq):
    # Fused embedding gather: single batched lookup across tables (CPU NumPy proxy)
    uvec = _emb_tables["user"][r.user_id % N]
    pvecs = _emb_tables["pin"][[i % N for i in r.pin_ids]]
    scores = pvecs @ uvec
    return {"user_id": r.user_id, "scores": scores.tolist()}

@app.get("/status")
async def status(): return {"tables": list(_emb_tables.keys()), "dim": D, "rows_per_table": N}
