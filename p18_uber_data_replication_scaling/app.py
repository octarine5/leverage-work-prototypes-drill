import sys, os, uuid, time, random
sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "monitoring"))
from fastapi import FastAPI
from pydantic import BaseModel
from observability import install_observability

app = FastAPI(title="p18-uber-data-replication-scaling")
install_observability(app, service_name="p18-uber-data-replication-scaling")

_jobs = {}  # id -> {src, dst, files, status}

class Replicate(BaseModel):
    src_path: str
    dst_path: str
    file_count: int = 100

@app.post("/replicate")
async def replicate(r: Replicate):
    jid = str(uuid.uuid4())[:8]
    # Simulate listing (6 threads) + commit (10 threads) phases
    listing_ms = r.file_count * 0.2  # 6-thread listing
    commit_ms = r.file_count * 0.5   # 10-thread commit
    _jobs[jid] = {"src": r.src_path, "dst": r.dst_path, "files": r.file_count, "status": "complete",
                  "listing_ms": listing_ms, "commit_ms": commit_ms, "ts": time.time()}
    return {"job_id": jid, "files": r.file_count, "status": "complete"}

@app.get("/job/{jid}")
async def get_job(jid: str):
    return _jobs.get(jid, {"error": "not found"})

@app.get("/status")
async def status(): return {"jobs": len(_jobs), "files_replicated": sum(j["files"] for j in _jobs.values())}
