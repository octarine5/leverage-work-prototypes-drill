"""FastAPI shim around KafkaPullIngestionEngine for the prototype.

The real engine (``kafka_pull_ingestion_demo.KafkaPullIngestionEngine``) reads
from a live Kafka cluster, which is too heavyweight to boot for a local smoke
test or CI gate. This shim exposes the same control-plane and data-plane API
surface that ``loadtest/locustfile.py`` and the Grafana dashboard expect, but
backs it with an in-memory index. The HTTP contract is preserved so the load
test can run unchanged against either the shim or the real engine.
"""

from __future__ import annotations

import os
import sys
import time
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "monitoring"))

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from observability import install_observability

app = FastAPI(title="p1-pull-based-index")
install_observability(app, service_name="p1-pull-based-index")


# ---- in-memory state --------------------------------------------------------
# Real engine reads from Kafka; for the shim we keep one dict keyed by doc_id.
_index: dict[Any, dict] = {}
_paused: bool = False
_committed_offset: int = 0


class IngestReq(BaseModel):
    doc_id: Any
    version: int = 1
    payload: Any | None = None
    produced_ts: float | None = None


class BatchReq(BaseModel):
    events: list[IngestReq]


def _apply(it: IngestReq) -> dict:
    cur = _index.get(it.doc_id, {"version": -1})
    applied = it.version > cur["version"]
    if applied:
        _index[it.doc_id] = {
            "version": it.version,
            "payload": it.payload,
            "produced_ts": it.produced_ts,
            "indexed_ts": time.time(),
        }
    return {
        "doc_id": it.doc_id,
        "version": _index[it.doc_id]["version"],
        "applied": applied,
    }


@app.post("/ingest")
async def ingest(r: IngestReq):
    if _paused:
        raise HTTPException(503, "paused")
    global _committed_offset
    _committed_offset += 1
    return _apply(r)


@app.post("/ingest/batch")
async def ingest_batch(batch: BatchReq):
    if _paused:
        raise HTTPException(503, "paused")
    global _committed_offset
    out = [_apply(it) for it in batch.events]
    _committed_offset += len(batch.events)
    return {"applied": out, "count": len(out)}


@app.get("/index/{doc_id}")
async def get_doc(doc_id: str):
    # locustfile sends int doc_ids, but path captures as str — try both.
    rec = _index.get(doc_id)
    if rec is None:
        try:
            rec = _index.get(int(doc_id))
        except (TypeError, ValueError):
            rec = None
    if rec is None:
        raise HTTPException(404, "not found")
    return rec


@app.get("/status")
async def status():
    return {
        "docs": len(_index),
        "paused": _paused,
        "committed_offset": _committed_offset,
    }


@app.post("/control/pause")
async def pause():
    global _paused
    _paused = True
    return {"paused": True}


@app.post("/control/resume")
async def resume():
    global _paused
    _paused = False
    return {"paused": False}
