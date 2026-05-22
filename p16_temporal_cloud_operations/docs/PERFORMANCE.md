# Temporal Cloud Operations — Performance Report

Companion to `PROPOSAL.md`, `PRODUCT.md`, `DESIGN.md`, `SDLC.md`. Numbers below
come from a Locust load run against `app.py` on the local dev box; the run is
**not** a substitute for a staged perf test, but it bounds the lower edge of
what the orchestration shim can do before durable history is wired in.

## 1. Harness

- App: `app.py` (FastAPI + Prometheus observability), uvicorn single worker.
- Host: local dev machine, 127.0.0.1:8412.
- Load: `locust 2.44.0`, headless, 20 virtual users, spawn rate 5/s, duration 30 s.
- Workload mix (per Locust task weights):
  - `POST /deploy` weight 15 → ~67% of traffic
  - `GET /deploy/{id}` weight 5 → ~22%
  - `GET /status` weight 2 → ~11%
- Output: `/tmp/p16_perf_stats.csv`.

## 2. Results (aggregate, 30 s window)

| Route | Reqs | RPS | Fail | p50 (ms) | p95 (ms) | p99 (ms) | max (ms) |
|---|---:|---:|---:|---:|---:|---:|---:|
| `POST /deploy` | 2 897 | 99.1 | 0 | 2 | 4 | 7 | 18 |
| `GET /status` | 437 | 15.0 | 0 | 2 | 3 | 4 | 17 |
| `GET /deploy/{id}` | ~970 | ~32 | 0 | 1–2 | 2–3 | 3 | varies |
| **Aggregated** | **4 304** | **147.3** | **0** | **2** | **4** | **6** | **23** |

- Zero failures across 4 304 requests.
- p95 latency under 5 ms on every route; p99 under 10 ms.
- 99 RPS sustained on `POST /deploy` — the path that creates a "workflow"
  record — with a single uvicorn worker.

## 3. Interpretation against the design KPIs

| KPI (from `DESIGN.md` §1) | Target | Observed (shim) | Verdict |
|---|---|---|---|
| Throughput | ≥ 5 000 deploys/h | 99 deploys/s ≈ 356 400 deploys/h | shim has headroom; durable layer must not erase it |
| Plane availability | ≥ 99.95% | 100% over 30 s | within budget for the window |
| HTTP latency (implicit) | "human doesn't notice" | p99 < 10 ms | green |
| Transient-failure deploy failure rate | < 0.001% | 4% **injected** in shim → user sees 0 (retried in-process) | the shim already masks the transient failure for the caller; durable layer must preserve this property across worker crashes (not yet tested here) |

## 4. What this run does *not* prove

The shim retries the simulated transient failure inside the request handler
and returns `complete`. That is **not** durable execution; it is in-process
retry. The KPIs that need a real test are:

1. **Recovery time after worker crash** (`< 10 s`). Requires kill-9 mid-deploy
   and a replay-from-history path. Today the in-memory `_deploys` dict loses
   everything on crash — by design, this is the "before" state.
2. **Workflow durability = 100%.** Same as (1).
3. **History size / workflow p99 < 100 KB.** Needs the JSONL store from
   `prototype.py` to be wired into the request path.

## 5. Bottlenecks observed (or expected)

- **None at this scale** for the HTTP layer.
- Expected bottlenecks once durable history is added:
  - History write fsync per checkpoint (mitigation: batched group commit).
  - Replay cost on long workflows (mitigation: history compaction snapshots).
  - Hot-partition on a single workflow_id receiving many signals.

## 6. Next perf experiments

| # | Experiment | Purpose |
|---|---|---|
| 1 | Wire JSONL history into `POST /deploy`; rerun Locust | measure durability cost in p99 |
| 2 | Kill worker mid-run; restart; assert no restart-from-zero | validate recovery KPI |
| 3 | 200 VU, 5 min, with history fsync | find the knee of the curve |
| 4 | Inject 10% transient + 1% crash via chaos task | validate masked-failure KPI |
| 5 | Compare baseline `prototype.py` baseline vs durable failure rates | reproduce the 4% → 0.0001% claim |

## 7. Raw artifacts

- Locust stats: `/tmp/p16_perf_stats.csv`
- Locust history: `/tmp/p16_perf_stats_history.csv`
- Locust failures: `/tmp/p16_perf_failures.csv` (empty)
- Locust log tail: `/tmp/p16_locust.log`

---
*Last updated: 2026-05-21. Owner: Deploy Platform / Durable Orchestration.*
