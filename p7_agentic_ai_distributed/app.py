import sys, os, time, uuid, random
sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "monitoring"))
from fastapi import FastAPI
from pydantic import BaseModel
from observability import install_observability

app = FastAPI(title="p7-agentic-ai-distributed")
install_observability(app, service_name="p7-agentic-ai-distributed")

_invocations = {}  # id -> {tool, status, retries, result}

class ToolInvoke(BaseModel):
    tool: str
    args: dict = {}
    max_retries: int = 3

@app.post("/tools/invoke")
async def invoke(req: ToolInvoke):
    iid = str(uuid.uuid4())[:8]
    # Simulate transient failure with retry
    for attempt in range(req.max_retries + 1):
        # 20% transient failure on first try, 5% on retry
        if random.random() < (0.2 if attempt == 0 else 0.05):
            continue
        _invocations[iid] = {"tool": req.tool, "status": "ok", "retries": attempt, "result": f"output of {req.tool}"}
        return _invocations[iid] | {"id": iid}
    _invocations[iid] = {"tool": req.tool, "status": "failed", "retries": req.max_retries, "result": None}
    return _invocations[iid] | {"id": iid}

@app.get("/invocations/{iid}")
async def get_inv(iid: str):
    return _invocations.get(iid, {"error": "not found"})

@app.get("/status")
async def status(): return {"invocations": len(_invocations), "successful": sum(1 for i in _invocations.values() if i["status"]=="ok")}
