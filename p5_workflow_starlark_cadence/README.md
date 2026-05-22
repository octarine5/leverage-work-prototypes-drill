# Mini Starlark Worker + Cadence-style Replay (Prototype)

This prototype demonstrates the blog post idea: submit compressed `.star` workflows to a worker that executes Starlark with deterministic, sandboxed extensions mapped to Cadence-like primitives (durable timers, side effects, activities).

## What it shows
- Baseline JSON/YAML-style DSL runner to illustrate expressiveness and blocking timers.
- History recorder with replay cursor (Cadence-inspired).
- Starlark interpreter with safe built-ins: `sleep(seconds)`, `uuid()`, and `http.do(url=...)` that record/replay side effects.
- Tarball loader: accept a `.tar.gz` bundle of `.star` files and execute an entry workflow function.
- Benchmark harness comparing baseline vs Starlark+replay (illustrative only).

## Running
```bash
go run ./...
```

Notes:
- Dependencies: `go.starlark.net` is declared in `go.mod`. Running will fetch it (requires network).
- HTTP is stubbed by default for deterministic/offline runs. Set `REAL_HTTP=1` to let `http.do` perform real GET requests (network required).
- Baseline DSL uses real sleeping; runs are kept small in `main.go` to avoid long waits.

## Key files
- `main.go` – full prototype: history core, DSL baseline, Starlark worker, tarball pack/unpack, benchmark, and sample run output.
- `go.mod` – Go module and dependency declaration.

## Workflow shape (matches post)
The sample workflow (`workflow.star` inside an in-memory tarball) does:
```python
def my_workflow(p1, p2):
    sleep(seconds=1)
    u = uuid()
    body = http.do(url=p1)
    return {"uuid": u, "body_len": len(body), "p2": p2}
```

During replay, `uuid()` and `http.do()` read from recorded history instead of producing new side effects, demonstrating deterministic execution.
