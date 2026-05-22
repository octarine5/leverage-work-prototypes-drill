import sys, os, time
sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "monitoring"))
from fastapi import FastAPI
from pydantic import BaseModel
from observability import (
    install_observability,
    record_decision,
    set_shard_spend,
    set_shard_leader,
    record_overflow,
)

app = FastAPI(title="p13-ads-pacing-twitter")
install_observability(app, service_name="p13-ads-pacing-twitter")

# Shard state: 24 shards, each holds budget + spent
_NUM_SHARDS = 24
_shards = {i: {"campaigns": {}, "leader": (i == 0)} for i in range(_NUM_SHARDS)}

# Seed leader gauges so /metrics is non-empty before traffic.
for _s in range(_NUM_SHARDS):
    set_shard_leader(_s, _shards[_s]["leader"])


class CampaignBudget(BaseModel):
    campaign_id: str
    daily_budget: float


@app.post("/campaign/budget")
async def set_budget(c: CampaignBudget):
    shard = hash(c.campaign_id) % _NUM_SHARDS
    _shards[shard]["campaigns"][c.campaign_id] = {"budget": c.daily_budget, "spent": 0.0, "ts": time.time()}
    return {"shard": shard, "campaign_id": c.campaign_id, "budget": c.daily_budget}


class Impression(BaseModel):
    campaign_id: str
    cost: float


@app.post("/impression")
async def impression(i: Impression):
    shard = hash(i.campaign_id) % _NUM_SHARDS
    state = _shards[shard]["campaigns"].get(i.campaign_id)
    if not state:
        record_decision("unknown")
        return {"served": False, "reason": "unknown campaign"}
    if state["spent"] + i.cost > state["budget"]:
        record_decision("budget_exhausted")
        record_overflow(max(0.0, (state["spent"] + i.cost) - state["budget"]))
        return {"served": False, "reason": "budget exhausted", "spent": state["spent"], "budget": state["budget"]}
    state["spent"] += i.cost
    record_decision("served")
    # Approximate per-shard spend gauge (sum across campaigns in that shard).
    shard_total = sum(c["spent"] for c in _shards[shard]["campaigns"].values())
    set_shard_spend(shard, shard_total)
    return {"served": True, "spent": state["spent"], "remaining": state["budget"] - state["spent"]}


@app.get("/pacing/{campaign_id}")
async def pacing(campaign_id: str):
    shard = hash(campaign_id) % _NUM_SHARDS
    return {"shard": shard, **(_shards[shard]["campaigns"].get(campaign_id, {"error": "unknown"}))}


@app.get("/status")
async def status():
    return {"shards": _NUM_SHARDS, "total_campaigns": sum(len(s["campaigns"]) for s in _shards.values())}
