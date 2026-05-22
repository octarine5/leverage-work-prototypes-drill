import sys, os, time, uuid
sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "monitoring"))
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from observability import install_observability

app = FastAPI(title="p5-workflow-starlark-cadence")
install_observability(app, service_name="p5-workflow-starlark-cadence")

# Workflow store: id -> {history: [events], status: "running|complete|failed"}
_workflows = {}

class StartWorkflow(BaseModel):
    workflow_def: str = "default"  # placeholder for Starlark source
    inputs: dict = {}

@app.post("/workflow/start")
async def start(req: StartWorkflow):
    wid = str(uuid.uuid4())[:8]
    _workflows[wid] = {"history": [{"event":"started","ts":time.time(),"inputs":req.inputs}], "status":"running", "def": req.workflow_def}
    return {"workflow_id": wid, "status": "running"}

@app.post("/workflow/{wid}/step")
async def step(wid: str, event: dict):
    if wid not in _workflows: raise HTTPException(404, "workflow not found")
    _workflows[wid]["history"].append({**event, "ts": time.time()})
    if event.get("event") == "complete":
        _workflows[wid]["status"] = "complete"
    return {"workflow_id": wid, "status": _workflows[wid]["status"], "history_len": len(_workflows[wid]["history"])}

@app.get("/workflow/{wid}")
async def get_workflow(wid: str):
    if wid not in _workflows: raise HTTPException(404, "workflow not found")
    return _workflows[wid]

@app.get("/status")
async def status(): return {"workflows": len(_workflows), "running": sum(1 for w in _workflows.values() if w["status"]=="running")}
