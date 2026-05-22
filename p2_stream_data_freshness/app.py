"""FastAPI service for stream freshness prototype."""
import sys, os, time
sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "monitoring"))
from fastapi import FastAPI
from pydantic import BaseModel
from observability import install_observability

app = FastAPI(title="p2-stream-data-freshness")
install_observability(app, service_name="p2-stream-data-freshness")

# In-memory shim of the streaming pipeline
_events = []  # (ts, key, value)
_last_compact = time.time()
_compact_threshold = 100

class Event(BaseModel):
    key: str
    value: dict

@app.post("/events")
async def ingest(e: Event):
    _events.append((time.time(), e.key, e.value))
    return {"ingested": True, "queue_depth": len(_events)}

@app.get("/freshness")
async def freshness():
    if not _events:
        return {"freshness_seconds": 0.0, "queue_depth": 0}
    return {"freshness_seconds": time.time() - _events[-1][0], "queue_depth": len(_events)}

@app.post("/compact")
async def compact():
    global _events, _last_compact
    # Dedup by key, keep latest
    latest = {}
    for ts, k, v in _events:
        latest[k] = (ts, v)
    _events = [(ts, k, v) for k, (ts, v) in latest.items()]
    _last_compact = time.time()
    return {"compacted": len(_events), "last_compact": _last_compact}

@app.get("/status")
async def status():
    return {"queue_depth": len(_events), "last_compact": _last_compact}
