# Starlark + Cadence-Style Durable Workflow Runner — Design Doc

Status: design prototype; productionization scaffolding deferred.
Companion to `PROPOSAL.md`. Covers the four engineering anchors:
**(1) Service KPIs** · **(2) Interface** · **(3) Modules** · **(4) Key design decisions**.

## 1. Service KPIs (SLOs / SLIs)

| Tier | Metric | Target | Measurement | Error budget | Alert at |
|---|---|---|---|---|---|
| Latency | workflow start p50 | < 50 ms | `workflow_start_seconds{quantile="0.5"}` | — | > 100 ms |
| Latency | workflow start p99 | < 200 ms | `workflow_start_seconds{quantile="0.99"}` | 0.1% | > 400 ms |
| Throughput | sustained starts | ≥ 500 /s | `rate(workflows_started_total[1m])` | — | < 80% |
| Correctness | replay determinism pass | 100% | replay test suite | 0 | any drift |
| Recovery | resume time after crash | < 5 s | history replay duration | — | > 15 s |
| Availability | worker pool health | ≥ 99.9% | healthy workers / total | 43 min/mo | < 99.5% |
| Cost | $ / 1M workflow executions | < $4 | (worker$ + storage$) / executions | — | > $8 |

**SLO derivation.** Start latency target driven by interactive use cases (deploy bot). Resume <5s is the threshold below which on-call won't notice. 100% replay determinism is non-negotiable for an exactly-once orchestration platform.

## 2. Interface

### 2.1 Worker API (sketch from `main.go`)

| Method | Path | Purpose | Request | Response | Errors |
|---|---|---|---|---|---|
| GET | `/health` | Liveness | — | `{"status":"ok"}` | 503 |
| POST | `/v1/workflows` | Submit `.tar.gz` bundle + entry function | multipart bundle + `{entry, args}` | `{workflow_id}` | 4xx |
| GET | `/v1/workflows/{id}` | Status + result | — | `{state, result, history_uri}` | 404 |
| POST | `/v1/workflows/{id}/cancel` | Cancel running workflow | — | `{state:"canceled"}` | 409 |
| GET | `/v1/workflows/{id}/history` | Stream history events | SSE | event stream | 404 |
| GET | `/metrics` | Prometheus | — | text/plain | — |

### 2.2 Event interface

| Topic / Stream | Direction | Schema | Partition key | Retention |
|---|---|---|---|---|
| `workflow.events` | out | `{workflow_id, seq, kind, payload}` | workflow_id | 30 d |
| `workflow.completed` | out | `{workflow_id, result, ts}` | workflow_id | 90 d |

### 2.3 Backwards-compatibility policy

- Starlark builtin surface (`sleep`, `uuid`, `http.do`) is versioned — adding builtins is additive; removing requires a major.
- History event schema additive; replay must accept old events.
- Bundle format (`.tar.gz` with `workflow.star` + manifest) frozen at v1.

## 3. Module map

Sketched from `main.go`:

```
src/workflow_runner/
├── history.go           # event store + cursor (record/replay)
├── interpreter.go       # Starlark sandbox + builtin registration
├── builtins/
│   ├── sleep.go         # deterministic timer
│   ├── uuid.go          # recorded uuid
│   └── http.go          # recorded http.do
├── bundle.go            # tar.gz pack/unpack
├── worker.go            # poll task queue, execute or replay
├── dsl_baseline.go      # legacy JSON/YAML runner (for benchmark)
└── benchmark.go         # baseline vs starlark+replay harness
```

| Module | Responsibility | Stable contract | Notes |
|---|---|---|---|
| `history.go` | Persisted event log + cursor | event schema + cursor API | Single source of truth |
| `interpreter.go` | Starlark execution sandbox | builtin registration | No reflection escape |
| `builtins/*` | Side-effecting primitives | always record-or-replay | Must be deterministic |
| `bundle.go` | Workflow artifact format | `.tar.gz` schema | Immutable per version |
| `worker.go` | Task pickup + dispatch | task queue protocol | Stateless |

Dependency direction: `worker → interpreter → builtins → history`; `bundle → worker`. No back-edges.

## 4. Key design decisions (ADR-lite)

### ADR-001 — Starlark over a custom JSON/YAML DSL

- **Context.** In-house DSL hit its expressiveness ceiling: loops, conditionals, composition were hand-rolled and brittle. Authors wanted Python-like syntax without Python's nondeterminism.
- **Options considered.**
  1. Extend JSON/YAML DSL with custom keywords.
  2. Embed Lua or Wasm.
  3. Embed Starlark (`go.starlark.net`) — Python-subset, sandboxed, deterministic-by-default.
- **Decision.** Option 3 — Starlark.
- **Trade-off accepted.** New language for authors to learn; small builtin surface limits some patterns.
- **Reversal cost.** Medium — would require rewriting workflows.

### ADR-002 — Record-on-first-run, read-on-replay for side effects

- **Context.** Crash recovery and retries need to reproduce the same outputs from `uuid()` / `http.do()` / `sleep()` without re-issuing the real side effects.
- **Options considered.**
  1. Idempotency keys on every external call (caller-managed).
  2. Cadence-style history record + cursor (platform-managed).
  3. Two-phase commit with external sagas.
- **Decision.** Option 2 — history is the source of truth; builtins read from history during replay.
- **Trade-off accepted.** History store growth; replay must touch every prior event.
- **Reversal cost.** High — central to the model.

### ADR-003 — Tarball workflow bundle vs raw source

- **Context.** Workflows often import helpers; we need an atomic immutable artifact per version.
- **Options considered.**
  1. Pass raw `.star` source as payload.
  2. Git URL + sha pinning.
  3. `.tar.gz` bundle with manifest.
- **Decision.** Option 3 — `.tar.gz` with `workflow.star` entry, frozen at submit time.
- **Trade-off accepted.** Slightly heavier submit payload.
- **Reversal cost.** Low — both formats can coexist.

## 5. Failure modes & mitigations

| Failure | Detection | Mitigation | Owner |
|---|---|---|---|
| Worker crash mid-execution | task-queue resubmit | replay from history on new worker | service |
| Side-effect re-issued on replay | replay test diff | enforce builtin recording at compile-time | service |
| History store unavailable | write-error alert | block new starts; resume not safe | platform |
| Sandbox escape (Starlark CVE) | security advisory | upgrade lib; quarantine bundle | security |
| Bundle tampering | sha mismatch | reject + audit log | service |

## 6. Open questions

- Do we support child workflows (and at what fan-out cap)?
- Where does the history store live — Postgres, Cassandra, or a Temporal-managed backend?

---
*Last updated: 2026-05-21. Owner: Workflow Platform.*
