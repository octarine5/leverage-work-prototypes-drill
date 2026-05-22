import sys, os, time, uuid
sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "monitoring"))
from fastapi import FastAPI
from pydantic import BaseModel
from observability import install_observability

app = FastAPI(title="p11-ads-event-pipeline")
install_observability(app, service_name="p11-ads-event-pipeline")

_events = []  # ads events with reference tokens
_registry = {f"ad{i}": {"campaign":f"c{i//10}", "creative":f"cr{i}"} for i in range(100)}

class AdEvent(BaseModel):
    event_type: str  # impression | click | conversion
    ad_id: str
    user_id: str

@app.post("/event")
async def event(e: AdEvent):
    if e.ad_id not in _registry:
        return {"error": "unknown ad_id"}
    token = str(uuid.uuid4())[:8]
    _events.append({"token": token, "ts": time.time(), **e.model_dump()})
    return {"token": token, "registered": True, "metadata": _registry[e.ad_id]}

@app.get("/events")
async def list_events(limit: int = 100):
    return _events[-limit:]

@app.get("/registry/{ad_id}")
async def get_ad(ad_id: str):
    return _registry.get(ad_id, {"error": "not found"})

@app.get("/status")
async def status(): return {"events": len(_events), "ads": len(_registry)}
