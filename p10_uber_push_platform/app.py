"""FastAPI shim for the RAMEN-style push platform prototype.

Models the bidirectional push + per-message ack flow from DESIGN.md
(ADR-001, ADR-002) without wiring real gRPC bidi streams. The in-memory
`_pending` dict stands in for `inflight.py`; per-message ack triggers
immediate clear, matching the production design.
"""
import sys, os, time, uuid, asyncio
sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "monitoring"))
from fastapi import FastAPI
from pydantic import BaseModel
from observability import install_observability

app = FastAPI(title="p10-uber-push-platform")
install_observability(app, service_name="p10-uber-push-platform")

_pending: dict[str, dict] = {}   # msg_id -> {user, payload, ts, acked}
_users: dict[str, float] = {}    # user_id -> last_seen_ts


class PushMsg(BaseModel):
    user_id: str
    payload: dict


@app.post("/push")
async def push(m: PushMsg):
    mid = str(uuid.uuid4())[:8]
    _pending[mid] = {"user": m.user_id, "payload": m.payload, "ts": time.time(), "acked": False}
    return {"msg_id": mid, "queued": True}


@app.post("/ack/{mid}")
async def ack(mid: str):
    if mid in _pending:
        _pending[mid]["acked"] = True
    return {"msg_id": mid, "acked": _pending.get(mid, {}).get("acked", False)}


@app.get("/pending/{user_id}")
async def pending(user_id: str):
    return {
        "user_id": user_id,
        "messages": [
            {"msg_id": k, **v}
            for k, v in _pending.items()
            if v["user"] == user_id and not v["acked"]
        ],
    }


@app.get("/status")
async def status():
    return {
        "pending": sum(1 for v in _pending.values() if not v["acked"]),
        "acked": sum(1 for v in _pending.values() if v["acked"]),
    }
