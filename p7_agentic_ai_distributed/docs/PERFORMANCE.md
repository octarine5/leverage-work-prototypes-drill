# PERFORMANCE.md — p7 Agentic AI Distributed (Durable MCP Tool Calls)

> Wave-3. Numbers in section 1 are real, measured against the FastAPI stub on
> a MacBook Pro (M-series, Python 3.14). Section 2 is forecast (📐) for the
> production Temporal-backed deployment with real MCP tool servers.

## 1. Real measurements — Wave-3 stub

**Setup.** `uvicorn app:app` on 127.0.0.1:8405; Locust headless, 20 users,
ramp 5/s, 30s soak. Workload mix: 20 invoke : 2 status. The handler simulates
20% transient failure on attempt 0, 5% on subsequent retries, up to
`max_retries=3` (so post-retry success ≈ `1 - 0.2·0.05·0.05·0.05` ≈ 99.998%).

| Metric | Value |
|---|---|
| Aggregated RPS | **146.4** |
| `/tools/invoke` RPS | 132.6 |
| `/tools/invoke` p50 / p95 / p99 / p100 | **2 / 4 / 6 / 19 ms** |
| `/status` p50 / p95 / p99 | 2 / 4 / 5 ms |
| Total requests | 4,353 |
| Failures | **0 (0.00%)** |
| Total invocations recorded | 3,943 |
| Post-retry success rate | **100.0%** (3,943 / 3,943) |
| Average content size (invoke) | 132 bytes |

Raw output: `/tmp/p7_perf_stats.csv`, `/tmp/p7_locust.log`.

**Observations.**

- Retry loop is in-process and CPU-bound — latency stays flat (p99 = 6 ms)
  because the only work is `random.random()` and dict insertion.
- Locust shaped 146 RPS at 20 concurrent users (~140 ms think time per user,
  matching `wait_time = between(0.05, 0.2)` + service time).
- Zero connection errors after switching from foreground `&` to `nohup …
  & disown` — earlier run was killed by shell SIGTERM mid-soak.
- The retry simulation collapses to a single HTTP turn; this gives an
  honest **upper bound** on what the durable layer can add without a real
  workflow engine in the loop.

## 2. Production forecast — Temporal + real MCP tools (📐)

These numbers are **modeled, not measured**. They reflect what we expect once
`/tools/invoke` calls `start_workflow` and a worker pool executes the activity
against a real upstream MCP tool server.

| Metric | Forecast | Reasoning |
|---|---|---|
| 📐 Gateway overhead p99 (Temporal start + history append) | 30–80 ms | Two RPCs to Temporal frontend + persistence write. Bench from Temporal blog: ~10 ms p50, ~50 ms p99 on Postgres-backed cluster. |
| 📐 End-to-end p99 (tool call = 300 ms upstream) | 350–450 ms | Upstream dominates; gateway adds < 25%. |
| 📐 Sustained RPS / worker pod (4 vCPU) | 200–400 | Bounded by async activity slots (default 100) and upstream concurrency. |
| 📐 Post-retry success rate, upstream 95% available | > 99.9% | `maximum_attempts=10`, exponential backoff 2s → 60s; covers 5-minute upstream blips. |
| 📐 Retry amplification on healthy upstream | 1.02–1.08× | Most retries are the "first failure 5%" tail. |
| 📐 History size per workflow (3 attempts) | 6–10 KB | Activity scheduled/started/completed events × 3 + workflow events. |
| 📐 Worker memory per 1k in-flight workflows | < 200 MB | Workflows are sticky-cached but small; activity execution is the heavy bit. |
| 📐 Cost per 1k tool calls (gateway only) | $0.005–0.02 | Temporal Cloud per-action pricing × ~6 actions/workflow; self-host cheaper. |

## 3. Bottlenecks & next steps

1. **Temporal frontend latency dominates the gateway budget** once we wire
   `mcp_durable_tool.py` in — co-locate the worker with the frontend or use
   the SDK's "eager workflow start" to skip one RPC.
2. **Activity slots are the throughput knob.** Per-worker `max_concurrent_
   activities` defaults to 100; size to `2 × upstream_concurrency_limit`.
3. **Per-tenant queues** are required before multi-tenant rollout — a single
   noisy tenant hitting a slow tool will starve the global task queue.
4. **Replay tests** must run in CI for every workflow change; non-determinism
   bugs are silent until a worker restart.
5. **Cardinality on metrics**: label `tool` only, not `args`. Drop
   `tenant_id` from histograms; keep on counters.

## 4. Regression gate

Merge to `main` requires:

- `/tools/invoke` p99 ≤ **15 ms** (current 6 ms; 2.5× headroom).
- Aggregated RPS ≥ **120** at 20 users / 30 s.
- Zero connection errors over the soak.

Baseline CSV checked in at `tests/baselines/p7_perf_stats.csv` after each
green release.
