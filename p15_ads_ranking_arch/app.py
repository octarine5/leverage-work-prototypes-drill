import sys, os, random, time
sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "monitoring"))
from fastapi import FastAPI
from pydantic import BaseModel
from observability import install_observability

app = FastAPI(title="p15-ads-ranking-arch")
install_observability(app, service_name="p15-ads-ranking-arch")

# Synthetic ad inventory
_ads = [{"id": f"ad{i}", "category": f"c{i%20}", "ctr": random.random()} for i in range(2000)]

class RankReq(BaseModel):
    user_id: str
    context: dict = {}
    n: int = 50

@app.post("/rank")
async def rank(r: RankReq):
    # Stage 1: pre-filter (drop 10%)
    pool = [a for a in _ads if random.random() > 0.1]
    # Stage 2: ensemble retrieval (sort by ctr * random weight)
    scored = sorted(pool, key=lambda a: -(a["ctr"] * random.random()))[:500]
    # Stage 3: bounded scoring (top 100)
    top = sorted(scored, key=lambda a: -a["ctr"])[:100]
    # Stage 4: diversity (one per category)
    seen = set()
    diverse = []
    for a in top:
        if a["category"] not in seen:
            diverse.append(a); seen.add(a["category"])
        if len(diverse) >= r.n: break
    return {"ads": diverse[:r.n], "stages": {"prefilter": len(pool), "retrieval": len(scored), "score": len(top), "diversity": len(diverse)}}

@app.get("/status")
async def status(): return {"inventory": len(_ads)}
