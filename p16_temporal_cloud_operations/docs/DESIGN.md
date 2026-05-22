# Temporal Cloud Operations (Durable Deployments) — Design Doc

Status: design prototype; productionization scaffolding deferred.
Companion to `PROPOSAL.md`. Covers the four engineering anchors:
**(1) Service KPIs** · **(2) Interface** · **(3) Modules** · **(4) Key design decisions**.

## 1. Service KPIs (SLOs / SLIs)

| Tier | Metric | Target | Measurement | Error budget | Alert at |
|---|---|---|---|---|---|
| Reliability | deploy failure (transient) rate | < 0.001% | `transient_failures / deploys` | 0.001% | > 0.01% |
| Durability | step progress retained on crash | 100% | resume vs restart counter | 0 | any restart-from-zero |
| Latency | recovery time after worker crash | < 10 s | crash → resume timer | — | > 30 s |
| Throughput | deploys / hour | ≥ 5000 | counter | — | < 80% |
| Cost | unnecessary child workflows | 0 | child_workflow / parent ratio audit | — | > 2x baseline |
| Availability | workflow service uptime | ≥ 99.95% | `1 - 5xx/total` | 22 min/mo | < 99.9% |
| Storage | history size / workflow | < 100 KB p99 | gauge | — | > 1 MB |

**SLO derivation.** 0.001% transient failure rate is the Netflix-reported anchor for fully durable orchestration. Recovery <10 s is the "human doesn't notice" line. History size guard prevents replay-cost explosion.

## 2. Interface

### 2.1 Workflow API (sketch from `prototype.py`)

| Method | Path | Purpose | Request | Response | Errors |
|---|---|---|---|---|---|
| GET | `/health` | Liveness | — | `{"status":"ok"}` | 503 |
| POST | `/v1/deployments` | Start a deployment workflow | `{spec, params}` | `{workflow_id}` | 4xx |
| GET | `/v1/deployments/{id}` | Status + step progress | — | `{state, completed_steps, current}` | 404 |
| POST | `/v1/deployments/{id}/cancel` | Cancel | — | `{state:"canceled"}` | 409 |
| GET | `/v1/deployments/{id}/history` | Stream events | SSE | event stream | 404 |
| GET | `/metrics` | Prometheus | — | text/plain | — |

### 2.2 Event interface

| Topic / Stream | Direction | Schema | Partition key | Retention |
|---|---|---|---|---|
| `deploy.events` | out | `{workflow_id, seq, kind, step, ts}` | workflow_id | 30 d |
| `deploy.completed` | out | `{workflow_id, result, ts}` | workflow_id | 90 d |

### 2.3 Backwards-compatibility policy

- Workflow versioned; live workflows pin to their submit-time version.
- Step interface (activity signature) versioned; deprecation window 1 release.
- Event schema additive.

## 3. Module map

Sketched from `prototype.py`:

```
src/durable_deploy/
├── history_store.py     # JSONL per-deployment event log
├── baseline_runner.py   # naive runner (loses progress on crash)
├── durable_runner.py    # persists per-step events; resumes
├── steps/
│   └── cloud_ops.py     # step implementations (idempotent)
├── failure_inject.py    # transient + crash injection (benchmark)
└── benchmark.py         # baseline vs durable failure-rate harness
```

| Module | Responsibility | Stable contract | Notes |
|---|---|---|---|
| `history_store.py` | Append-only event log | `append(event)`/`load(id)` | Disk- or DB-backed |
| `baseline_runner.py` | Reference impl (no durability) | same step interface | Only used by benchmark |
| `durable_runner.py` | Persist + resume | step results idempotent | Standardized |
| `steps/cloud_ops.py` | Step lib | idempotent activities | Per-cloud impl |

Dependency direction: `durable_runner → history_store + steps`. `benchmark` runs both. No back-edges.

## 4. Key design decisions (ADR-lite)

### ADR-001 — Persisted history-log per workflow, replay on resume

- **Context.** Without per-step persistence, a crash means restarting from step 0; with it, we replay completed steps and pick up at the failed one.
- **Options considered.**
  1. No persistence (baseline).
  2. Persist completed-step markers.
  3. Persist full event history (chosen — matches Temporal model).
- **Decision.** Option 3 — full event history; replay re-derives state.
- **Trade-off accepted.** Storage growth and replay cost on long workflows.
- **Reversal cost.** High — central to the durability claim.

### ADR-002 — Idempotent step contracts

- **Context.** Re-execution must be safe; otherwise replay introduces side-effect dupes.
- **Options considered.**
  1. Trust authors to make steps idempotent (best practice).
  2. Wrap every step in a side-effect dedup helper.
  3. Combined: idempotency keys + dedup wrapper for non-idempotent calls.
- **Decision.** Option 3 — required contract + wrapper for known non-idempotent operations.
- **Trade-off accepted.** Author burden; dedup-state lifecycle.
- **Reversal cost.** Medium — refactoring steps.

### ADR-003 — Avoid unnecessary child workflows

- **Context.** Child workflows fan out cost (more history, more scheduling); the Netflix post calls this out as a known anti-pattern.
- **Options considered.**
  1. Encourage child workflows liberally.
  2. Limit children to true parallelism cases.
  3. Replace simple children with activities.
- **Decision.** Option 2 + 3 — children only for true parallel branches; everything else is an activity.
- **Trade-off accepted.** Slightly less compositional flexibility.
- **Reversal cost.** Low.

## 5. Failure modes & mitigations

| Failure | Detection | Mitigation | Owner |
|---|---|---|---|
| Worker crash mid-step | re-dispatch from queue | replay history, retry step | platform |
| Non-idempotent step replays twice | side-effect dedupe miss | idempotency key + audit | service |
| History store unavailable | write-fail rate | block new starts; resume not safe | platform |
| Long workflow replay timeout | replay duration alert | history compaction; checkpoint snapshots | service |
| Cost spike from child workflows | child / parent ratio alert | refactor to activities | service |

## 6. Open questions

- Snapshot compaction frequency for long-running workflows?
- Cross-cloud step library — do we keep separate per-cloud or unify behind an SPI?

---
*Last updated: 2026-05-21. Owner: Deploy Platform / Durable Orchestration.*
