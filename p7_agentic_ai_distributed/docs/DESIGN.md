# Durable Agentic AI on Temporal — Design Doc

Status: design prototype; productionization scaffolding deferred.
Companion to `PROPOSAL.md`. Covers the four engineering anchors:
**(1) Service KPIs** · **(2) Interface** · **(3) Modules** · **(4) Key design decisions**.

## 1. Service KPIs (SLOs / SLIs)

| Tier | Metric | Target | Measurement | Error budget | Alert at |
|---|---|---|---|---|---|
| Latency | agent decision p50 | < 200 ms | `tool_call_seconds{quantile="0.5"}` | — | > 500 ms |
| Latency | agent decision p99 | < 800 ms | `tool_call_seconds{quantile="0.99"}` | 0.1% | > 1500 ms |
| Reliability | completion rate (30% fail inject) | ≥ 99% | `completed / started` | 1% | < 97% |
| Coordination | overhead share | < 15% | `workflow_overhead / total_latency` | — | > 25% |
| Throughput | sustained tool calls | ≥ 1000 /s | `rate(tool_calls_total[1m])` | — | < 80% |
| Availability | worker health | ≥ 99.9% | active workers / total | 43 min/mo | < 99.5% |
| Cost | $ / 1M durable calls | < $7 | (worker$ + temporal$) / calls | — | > $14 |

**SLO derivation.** Decision-latency target chosen for chatty agent UX (typing-speed expectation). Completion rate ≥99% under 30% injection is what the prototype benchmark proves achievable. Coordination overhead <15% guards against the platform becoming the new bottleneck.

## 2. Interface

### 2.1 Tool API (sketch from `mcp_durable_tool.py` / `worker.py`)

| Method | Path | Purpose | Request | Response | Errors |
|---|---|---|---|---|---|
| GET | `/health` | Liveness | — | `{"status":"ok"}` | 503 |
| POST | `/v1/tools/{name}/invoke` | Durable tool invocation (starts workflow) | `{args, idempotency_key}` | `{workflow_id, result}` | 4xx |
| GET | `/v1/workflows/{id}` | Workflow status / history pointer | — | `{state, result, attempts}` | 404 |
| POST | `/v1/workflows/{id}/signal` | Send signal (cancel/retry) | `{kind, payload}` | `{}` | 409 |
| GET | `/metrics` | Prometheus | — | text/plain | — |

### 2.2 Event interface

| Topic / Stream | Direction | Schema | Partition key | Retention |
|---|---|---|---|---|
| `agent.tool.completed` | out | `{workflow_id, tool, args_hash, result, ts}` | workflow_id | 30 d |
| `agent.tool.failed` | out | `{workflow_id, tool, err, attempts, ts}` | workflow_id | 30 d |

### 2.3 Backwards-compatibility policy

- Tool argument schema versioned per tool; workflow code pinned to schema version.
- Activity retry policy is a per-workflow constant; changing it deploys a new workflow version.
- API additive within major version.

## 3. Module map

Sketched from `baseline.py`, `workflows.py`, `activities.py`, `mcp_durable_tool.py`, `worker.py`:

```
src/durable_agent/
├── workflows.py        # GetAlertsWorkflow (one per tool)
├── activities.py       # make_nws_request + retry/backoff policy
├── mcp_tool.py         # MCP-shaped tool wrapper that starts the workflow
├── worker.py           # Temporal worker registration
├── baseline.py         # naive async HTTP (for benchmark)
├── benchmark.py        # baseline vs durable under failure injection
└── alerts.py           # domain helper (NWS alert formatting)
```

| Module | Responsibility | Stable contract | Notes |
|---|---|---|---|
| `workflows.py` | Workflow definitions (deterministic) | workflow signature | Versioned |
| `activities.py` | Side-effecting tool calls + retry config | activity signature | Backoff per Temporal best practice |
| `mcp_tool.py` | MCP entrypoint that starts workflow | tool name + arg schema | Thin |
| `worker.py` | Worker registration + task queue | task queue name | Stateless |
| `baseline.py` | Reference naive impl | same input shape | Only used by benchmark |

Dependency direction: `mcp_tool → workflows → activities`; `worker → workflows + activities`. No back-edges.

## 4. Key design decisions (ADR-lite)

### ADR-001 — Start a workflow as the first operation, not the activity

- **Context.** If the tool handler does the HTTP call before starting the workflow, the call isn't durable; if it starts the workflow first, the workflow owns the activity and gets full retry/replay.
- **Options considered.**
  1. Tool handler calls activity directly (no workflow).
  2. Tool handler calls workflow, workflow calls activity (the chosen pattern).
  3. Tool handler is itself an activity inside a parent workflow.
- **Decision.** Option 2 — `mcp_tool.py` calls `StartWorkflow(GetAlertsWorkflow, ...)` and awaits result.
- **Trade-off accepted.** One extra round-trip vs the bare HTTP call.
- **Reversal cost.** Low — could revert per-tool.

### ADR-002 — Activity retry: infinite attempts, exponential backoff, 40s schedule-to-close

- **Context.** Transient cloud failures need aggressive retry, but unbounded latency is unacceptable.
- **Options considered.**
  1. Bounded retries (e.g., 5).
  2. Infinite retries, no upper time bound.
  3. Infinite attempts capped by `schedule_to_close_timeout=40s`.
- **Decision.** Option 3 — `max_attempts=0`, backoff 2s→1m, 2.0 coef, 40s cap.
- **Trade-off accepted.** Hard cap means very slow upstreams will time out — acceptable for agent UX.
- **Reversal cost.** Low — per-activity config.

### ADR-003 — Persistent worker pool over per-call process

- **Context.** Coordination overhead was ~40% of latency when each call spun up a fresh worker process.
- **Options considered.**
  1. Fresh process per call.
  2. Long-running persistent worker pool (chosen).
  3. Stateful single-process per agent.
- **Decision.** Option 2 — N workers per task queue, autoscaled.
- **Trade-off accepted.** Memory baseline cost; need health/restart story.
- **Reversal cost.** Low — just a deployment shape.

## 5. Failure modes & mitigations

| Failure | Detection | Mitigation | Owner |
|---|---|---|---|
| Upstream API down for >40s | activity timeout | workflow fails fast; agent fallback path | service |
| Worker crash mid-activity | Temporal re-dispatch | activity retried on another worker | platform |
| History store backpressure | write-latency alert | reduce write rate; shard task queue | platform |
| Tool argument schema drift | workflow versioning error | block + redeploy with new version | service |
| Coordination tax spike | overhead-share metric | scale workers; profile workflow logic | service |

## 6. Open questions

- Do we expose workflow IDs to agent prompts (for replay/debug) or hide them?
- Multi-tool composition: parent workflow with child workflows, or chained activities?

---
*Last updated: 2026-05-21. Owner: AI Platform / Durable Agents.*
