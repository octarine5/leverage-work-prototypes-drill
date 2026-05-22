import sys, os, time, uuid, random
sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "monitoring"))
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from observability import install_observability

app = FastAPI(title="p16-temporal-cloud-operations")
install_observability(app, service_name="p16-temporal-cloud-operations")

_deploys = {}  # id -> {status, history, retries}

class Deploy(BaseModel):
    service: str
    version: str
    region: str = "us-west-2"

@app.post("/deploy")
async def deploy(d: Deploy):
    did = str(uuid.uuid4())[:8]
    _deploys[did] = {"service": d.service, "version": d.version, "region": d.region, "status": "running", "history": [], "retries": 0}
    # Simulate transient failure 4% -> retry to 0
    if random.random() < 0.04:
        _deploys[did]["retries"] = 1; _deploys[did]["history"].append("transient_failure_retry")
    _deploys[did]["status"] = "complete"
    _deploys[did]["history"].append("complete")
    return {"deploy_id": did, "status": "complete", "retries": _deploys[did]["retries"]}

@app.get("/deploy/{did}")
async def get_deploy(did: str):
    if did not in _deploys: raise HTTPException(404, "not found")
    return _deploys[did]

@app.get("/status")
async def status(): return {"deploys": len(_deploys), "complete": sum(1 for d in _deploys.values() if d["status"]=="complete")}
