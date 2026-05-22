"""FastAPI shim for the TikTok-style video-LLM batch moderator (p17).

Stub does not run real Neuron inference; it returns simulated labels so the
load-test harness can exercise the API contract from docs/DESIGN.md. The
production swap is documented in PERFORMANCE.md (Inf2 + TP + INT8 + static
batching).
"""

import sys, os, time, uuid, random
sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "monitoring"))

from fastapi import FastAPI
from pydantic import BaseModel
from observability import (
    install_observability,
    record_batch,
    record_label,
    set_queue_depth,
)

app = FastAPI(title="p17-video-llm-tiktok-batch")
install_observability(app, service_name="p17-video-llm-tiktok-batch")

_jobs: dict = {}  # batch_id -> {video_count, status, results}


class ModerateBatch(BaseModel):
    video_urls: list[str]


@app.post("/moderate/batch")
async def moderate(b: ModerateBatch):
    bid = str(uuid.uuid4())[:8]
    started = time.perf_counter()
    # Simulated batched moderation - return labels.
    results = []
    for u in b.video_urls:
        label = random.choice(["safe", "sensitive", "blocked"])
        results.append({
            "url": u,
            "label": label,
            "confidence": random.random(),
        })
        record_label(label)
    elapsed = time.perf_counter() - started
    per_video = elapsed / max(1, len(b.video_urls))
    record_batch("complete", len(b.video_urls), per_video)
    _jobs[bid] = {
        "video_count": len(b.video_urls),
        "status": "complete",
        "results": results,
    }
    set_queue_depth(0)  # stub drains synchronously
    return {"batch_id": bid, "count": len(b.video_urls), "status": "complete"}


@app.get("/job/{bid}")
async def get_job(bid: str):
    return _jobs.get(bid, {"error": "not found"})


@app.get("/status")
async def status():
    return {
        "jobs": len(_jobs),
        "videos_moderated": sum(j["video_count"] for j in _jobs.values()),
    }
