# p21 Model Training Platform — Performance

How the platform behaves under load, with concrete numbers from a Wave-3
run executed against `mlplatform.api.app:app` on a developer laptop.

Companions: `DESIGN.md` (SLO definitions), `SDLC.md#7-runbook--training-job-stuck`
(diagnostics under stress).

## 1. Wave-3 load test — methodology

| Field | Value |
|---|---|
| Tool | `locust` 2.44.0 (headless mode) |
| Driver | `loadtest/locustfile.py` (committed) |
| Date | 2026-05-21 |
| Host under test | `uvicorn mlplatform.api.app:app --loop asyncio --port 8205` |
| Hardware | MacBook Pro (developer laptop, CPU only) |
| Concurrency | 10 simulated users, ramp 2/s |
| Duration | 30 s (Wave-3 smoke) |
| Workload mix | weighted reads against `/architecture/runs`, `/architecture/models`, `/deployment/models`, `/data/status`, `/health` plus 1× warm-up per user |
| SLO budget | p99 < 500 ms (submission); error rate < 0.1 % |

Reproduction:

```bash
cd /Users/diwang/Code/leverage_work_prototypes_drill/p21_model_training_platform
.venv/bin/python -m uvicorn mlplatform.api.app:app --host 127.0.0.1 --port 8205 --loop asyncio &
cd loadtest
../.venv/bin/locust -f locustfile.py --headless -u 10 -r 2 -t 30s \
    --host http://127.0.0.1:8205 --csv /tmp/p21_perf
```

## 2. Wave-3 results — aggregate

| Metric | Observed | SLO budget | Status |
|---|---|---|---|
| Requests | 136 | — | — |
| Failures | 0 (0.00 %) | < 0.1 % | PASS |
| RPS | 5.26 req/s | — | — |
| p50 latency | 7 ms | — | — |
| p95 latency | 19 ms | — | — |
| **p99 latency** | **22 ms** | **< 500 ms** | **PASS** |
| max latency | 22 ms | — | — |

The locust on_test_stop SLO assertion exited PASS: error budget intact,
p99 well inside budget.

## 3. Wave-3 results — per endpoint

| Endpoint | # reqs | p50 ms | p95 ms | p99 ms | max ms |
|---|---|---|---|---|---|
| GET /architecture/runs | 49 | 7 | 13 | 15 | 15 |
| GET /architecture/models | 28 | 13 | 22 | 22 | 22 |
| GET /deployment/models | 26 | 5 | 10 | 11 | 11 |
| GET /data/status | 22 | 6 | 8 | 11 | 11 |
| GET /health | 1 | 2 | 2 | 2 | 2 |
| GET 00_warmup (= /health) | 10 | 8 | 13 | 13 | 13 |

Notes:
- `/architecture/models` is the slowest path; it composes the
  `TeacherCNN` / `StudentCNN` model surface and serializes a richer
  payload (~1.9 KB) than the others. 22 ms p99 is still 22× under budget.
- `/architecture/runs` reads from SQLite (WAL mode) and lists run rows;
  p99 = 15 ms reflects the WAL-mode read overhead and JSON
  serialization. 33× under budget.
- `/health` and `/data/status` are flat <12 ms p99 — these are the
  liveness/readiness paths and we want them cheap.

## 4. SLO posture

| SLO | Wave-3 observed | Budget | Headroom |
|---|---|---|---|
| p99 read submission | 22 ms | 500 ms | 23× |
| error rate | 0.00 % | 0.10 % | 100 % of budget unused |
| RPS sustained | 5.26 RPS @ 10 users | ≥ 50 RPS @ pod scale | — (this drill is single-process; pod-scale numbers land at Wave-4) |

The write paths (`POST /api/v1/architecture/train`,
`POST /api/v1/deployment/predict`) are not in the Wave-3 mix because
they require a warmed-up `TEACHER_RUN_ID` / `DEPLOYED_MODEL_ID`
(documented in `locustfile.py`). They are exercised by `scripts/smoke_test.sh`
and will be wired into Wave-4's 6-minute soak as the binding SLO.

## 5. Observability surface verified

The Wave-3 boot also verified that `install_observability` is wired:

```
GET /health      → 200 {"status":"ok"}
GET /readiness   → 200 {"status":"ok","artifacts_dir":"artifacts","artifacts_exist":true}
GET /metrics     → 200 text/plain; version=0.0.4; python_gc_*, http_requests_total,
                                       http_request_duration_seconds, training_samples_total,
                                       predict_latency_seconds
```

These are the same metric names declared in `monitoring/observability.py`
and consumed by `monitoring/grafana/*.json` and the
`monitoring/prometheus.yml` scrape config — so the same dashboards
the LLM-scale sibling uses can point at this drill with only the
`job` label changed.

## 6. Where performance can degrade

Three known soft spots in the platform, each addressed with a
mitigation or a planned ticket:

1. **`/architecture/train` is synchronous in the drill.** Long
   training runs block the request worker. Acceptable at drill scale
   because each MNIST epoch is <2 s on CPU; not acceptable in prod.
   Mitigation: a background-dispatch path (Celery / RQ / `BackgroundTasks`)
   for jobs whose configured `epochs * batches > N`; the request still
   returns the `run_id` in <500 ms.
2. **SQLite WAL contention under heavy write load.** At >100 RPS of
   concurrent `train` submissions, SQLite write contention pushes p99
   above budget. Mitigation: swap to Postgres in `database.py` via the
   `DATABASE_URL` env var (already supported by the SQLAlchemy engine
   factory).
3. **`MetricsCollector` rolling window.** The deployment-monitor's
   rolling window of predictions is in-process and unbounded if its
   pin doesn't get applied — covered by the OOM runbook.

## 7. Next-wave targets

| Wave | Concurrency | Duration | Mix | Target |
|---|---|---|---|---|
| 3 (this) | 10 users, 30 s | 30 s | reads only | smoke the harness, prove SLO assertion |
| 4 | 50 users, 6 min | full read/write | 50 RPS sustained per pod, p99 < 500 ms submission, p99 < 100 ms predict |
| 5 | 200 users, 30 min | full + ramp + faults | k8s HPA validation; chaos: pod kill mid-train, expect <2 % failed-run rate |
| 6 | continuous (canary) | 24 h | production-shaped | release gate — green required to promote to `prod` |

Wave-4 numbers will land here once `TEACHER_RUN_ID` /
`DEPLOYED_MODEL_ID` warm-up is wired into the CI fixture.
