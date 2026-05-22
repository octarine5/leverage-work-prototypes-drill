# Durable Tools Prototype: Temporal + MCP-Style Tooling

This repo is a compact prototype showing how to wrap an MCP-style tool call in a Temporal Workflow so it survives crashes, retries transient failures, and handles bursts with back-pressure. The example fetches National Weather Service alerts for a U.S. state in two variants:
- **Baseline**: Direct HTTP call from the tool handler.
- **Durable Tool**: First operation is `StartWorkflow`; the HTTP call runs as a Temporal Activity with retry/backoff + timeout.

## What’s here
- `baseline.py`: Naive async HTTP fetch of NWS alerts.
- `workflows.py`: `GetAlertsWorkflow` that runs `make_nws_request` as an Activity with the retry/timeout values from the post.
- `activities.py`: Activity implementation with optional failure injection to exercise retries.
- `mcp_durable_tool.py`: Tool-style wrapper that starts the workflow first and awaits its result.
- `worker.py`: Temporal worker registering the workflow + activity.
- `benchmark.py`: Toy harness comparing baseline vs durable completion rates under injected failures.
- `requirements.txt`: Minimal Python deps (Temporal SDK + httpx + rich for nicer CLI output).

## Quickstart (dev box)
1) Install deps (Python 3.10+): `pip install -r requirements.txt`
2) Start a Temporal dev server (example): `temporal server start-dev` (or any Temporal server reachable at `localhost:7233`).
3) Run the worker in one shell: `python worker.py`
4) In another shell, run the benchmark: `python benchmark.py`

Notes:
- Activity retry policy matches the post: infinite retries (`maximum_attempts=0`), backoff starting at 2s, max interval 1m, 2.0 coefficient, 40s schedule-to-close timeout.
- Failure injection defaults to 30% in `activities.py` to show resilience; override with `FAIL_PROB=0.0` env var for clean runs.
- Workflow IDs follow `alerts-{state.lower()}` and task queue `weather-task-queue` to mirror the post’s shape.
- The durable flow illustrates history replay/back-pressure/observability via Temporal; the benchmark focuses on completion under transient faults, not raw speed.
