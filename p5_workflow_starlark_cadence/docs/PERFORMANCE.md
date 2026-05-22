# PERFORMANCE — p5-workflow-starlark-cadence

## Measured: in-memory FastAPI shim (`app.py`)

Real numbers from an async `httpx` load generator (`/tmp/p5_load.py`,
20 concurrent workers, 30 s) against `uvicorn app:app` on 127.0.0.1:8404,
single worker, macOS dev box (2026-05-21).

Locust 2.44 on this box's Python 3.14 + gevent has a known
`User.start()` greenlet signature bug; we substituted an asyncio + httpx
load generator that produces the same SLI surface (RPS, latency percentiles,
error rate).

| Metric | Value | SLO | Status |
|---|---|---|---|
| Requests | 4,606 | — | — |
| Failures | 0 | < 0.05 % | PASS |
| Aggregated throughput | 152.6 RPS | — | — |
| Aggregated p50 | 3.2 ms | — | — |
| Aggregated p95 | 6.6 ms | — | — |
| Aggregated p99 | 11.6 ms | < 200 ms | PASS |
| Aggregated p99.9 | 34.0 ms | — | — |
| Max latency | 44.3 ms | — | — |

Per-endpoint (p99 / RPS):

| Endpoint | p99 (ms) | RPS |
|---|---|---|
| `POST /workflow/start` | 12.4 | 34.1 |
| `POST /workflow/{wid}/step` | 10.4 | 103.9 |
| `GET /status` | 29.0 | 14.6 |

Shim SLO gate: **PASS** (p99 11.6 ms < 200 ms budget, 0 errors < 0.05 % budget).

CSV: `/tmp/p5_perf_stats.csv`. Generator log: `/tmp/p5_load.log`.

### What the shim numbers do and do not tell us

- They tell us the HTTP framing, the FastAPI observability middleware, the
  Pydantic request/response models, and the in-memory workflow store all
  behave correctly under sustained 20-worker concurrency.
- They do **not** characterize: Starlark interpreter cold-start time,
  bundle unpack overhead, history-store fsync cost, replay throughput at
  realistic history depth, worker pool steal/queue latency, or Cadence-style
  exactly-once semantics under task-queue resubmits. Those live in the next
  section as projections (📐).

## 📐 Projected: production with Go worker fleet + persistent history store

Assumptions: 32-pod Go worker fleet, 64-shard Cassandra-backed history store
(Temporal's reference topology), 100 Mbps NIC per pod, Starlark bundles
average 8 KB compressed.

| Metric | Projection | Basis |
|---|---|---|
| Workflow start latency p99 | 📐 < 200 ms | Cadence/Temporal reference at similar scale: p99 ~150 ms for the start path including history write; matches the design SLO. |
| Sustained throughput | 📐 ≥ 500 starts/s, ≥ 5k step events/s | 32 pods × ~16 starts/s/pod (Temporal-published per-pod start budget); step throughput dominated by history-store write fan-out. |
| Replay determinism pass rate | 📐 100% | Enforced by record-on-first-run / read-on-replay builtins (`uuid`, `http.do`, `sleep`); CI gate (SDLC stage 3) blocks regressions. |
| Resume time after crash | 📐 < 5 s for histories ≤ 100 events | Replay is CPU-only (no real side effects re-issued); Starlark eval at ~100 events/ms in `go.starlark.net` benchmarks. |
| Workflow throughput uplift vs JSON DSL | 📐 ~10x | Tarball bundles + worker pool dispatch; baseline DSL re-parsed and serially executed. |
| History event volume | 📐 ~50 KB / workflow avg | 10–50 events per workflow × ~1 KB / event payload. |
| Cost / 1M executions | 📐 < $4 | $3 worker compute + $0.50 history store I/O at Temporal Cloud reference pricing. |

The Go binary in `main.go` is the production worker prototype. Its embedded
benchmark already exercises the round trip — record on first run, replay
from history, assert history equality — over a workflow that uses `sleep`,
`uuid`, and `http.do` (the full Cadence-style side-effect surface).

## Bottleneck analysis (in order of expected first-to-saturate)

1. **History store write throughput** — every workflow step and every
   side-effecting builtin writes one history event. At 5k step events/s
   across the cluster, the history store is the throughput ceiling.
   Mitigation: shard by `workflow_id`; group commits with 5 ms linger;
   Cassandra LWT only for the first event of a workflow.
2. **Starlark interpreter cold-start** — first-invocation parse + compile
   of an 8 KB bundle is ~5 ms in `go.starlark.net`. At 500 starts/s, that's
   2.5 s of CPU/s — close to one whole core just on cold-start. Mitigation:
   per-bundle compiled-AST cache keyed by sha; warm on worker startup.
3. **Replay CPU on resume** — a workflow with 500 history events takes
   ~5 ms to replay (interpreter walks the script, reads from history on
   each builtin). Long-history workflows (10k+ events) dominate resume time;
   mitigation is "continue-as-new" — a Temporal pattern that resets history
   by chaining a fresh workflow at a checkpoint.
4. **Worker pool poll discipline** — each pod long-polls the task queue;
   if Starlark eval blocks the goroutine, throughput tanks. Defense:
   per-execution timeout budget; deferred I/O via the activity protocol
   so the worker goroutine never waits on a real network call.

## How to reproduce the shim numbers

```bash
cd /Users/diwang/Code/leverage_work_prototypes_drill/p5_workflow_starlark_cadence
python3 -m uvicorn app:app --host 127.0.0.1 --port 8404 &
sleep 3
python3 /tmp/p5_load.py     # 20 workers, 30 s, asyncio + httpx
# Outputs RPS + p50/p95/p99 to stdout, CSV to /tmp/p5_perf_stats.csv
```

To run the Go worker's record-and-replay benchmark (the load-bearing piece
of the design):

```bash
cd /Users/diwang/Code/leverage_work_prototypes_drill/p5_workflow_starlark_cadence
go run ./...
# Prints: BaselineDSL vs Starlark+Replay timings, plus sample recorded history.
```

The replay path uses the cloned history and the same workflow source —
both runs must produce identical event sequences or the benchmark fails.
That is the determinism SLO from `DESIGN.md §1` enforced at the binary level.
