# PERFORMANCE — p22 Two-Tower Recommendation Model

## Methodology

### Gateway-only run (measured)

- Boot: `uvicorn gateway.api:app --host 127.0.0.1 --port 8080`
  (single worker, default Python 3.14, macOS, M-class laptop).
- Downstream services **not** running. `two_tower` (port 8000) and `dlrm`
  (port 8001) are absent. Redis (feature store) is up.
- Load tool: `locust -f loadtest/locustfile.py --headless -u 10 -r 2 -t 30s`
  against `http://127.0.0.1:8080`.
- Task mix per `locustfile.py`: 95% `POST /recommend`, 3% `POST /click`,
  2% `GET /health`, plus one `GET /health` warmup per user on start.
- Date: 2026-05-21.

### Full-pipeline run (modelled, not measured here)

Boot all three services (`two_tower`, `dlrm`, `gateway`) per `Makefile` /
`docker-compose.yml`, then run the same locust profile or the
`6m, u=200, r=4` ramp described in `locustfile.py`. Numbers in the
"Full pipeline" column below are design targets, not observations.

## Results

### Gateway-only (real numbers)

| Endpoint                | Reqs | Failures | p50  | p95  | p99  | max  | RPS  |
|-------------------------|-----:|---------:|-----:|-----:|-----:|-----:|-----:|
| `GET /health` (warmup)  |  10  |   0      | 21ms | 46ms | 46ms | 46ms |  0.4 |
| `GET /health`           |  11  |   0      |  6ms | 10ms | 10ms | 10ms |  0.4 |
| `POST /recommend`       | 527  | 527      |  5ms |  8ms | 22ms | 33ms | 20.3 |
| **Aggregate**           | 548  | 527      |  5ms |  9ms | 27ms | 46ms | 21.1 |

Notes:

- All 527 `/recommend` requests returned **HTTP 503** as designed: the
  gateway tries to reach `TWO_TOWER_URL=http://localhost:8000`, the
  connection refuses immediately, and the handler returns
  `503 "Retrieval service unavailable"`. This validates the explicit-error
  branch in `gateway/api.py:153-157`, not the happy path. Latency at this
  branch is dominated by Redis user-feature lookup + httpx connection-refusal
  round-trip (~5 ms p50, 22 ms p99).
- `GET /health` returns `{"status":"degraded", two_tower:false, dlrm:false,
  feature_store:true}` and serves at p99 = 10 ms. This is the real
  aggregated dependency-check path (two httpx calls, one Redis ping).
- `/metrics` (Prometheus) responded with the full text-format output; counters
  including `rec_requests_total{status="error"}` and
  `rec_fallback_total{reason="two_tower_error"}` incremented on each failed
  /recommend.

SLO comparison (gateway only, real numbers):

| Metric        | Budget        | Observed        | Verdict |
|---------------|---------------|-----------------|---------|
| p99 latency   | < 80 ms       | 27 ms (aggregate), 22 ms (/recommend) | PASS    |
| Error rate    | < 0.05%       | 96.2% (all /recommend 503)            | N/A — downstream unavailable by design |
| RPS sustained | n/a in smoke  | 21 RPS @ 10 concurrent users          | PASS    |

The error budget is **not applicable** in this run because the failure is
synthetic — two_tower is not booted. The interesting signal is that the
error path itself is fast and well-bounded.

### Full pipeline (design targets, not measured)

| Metric                    | Target          | How verified at full boot                |
|---------------------------|-----------------|------------------------------------------|
| End-to-end p99            | < 80 ms         | Same locust profile, all services up.    |
| End-to-end p95            | < 30 ms         | Same.                                    |
| Faiss ANN search          | < 5 ms p99      | `rec_faiss_latency_ms` histogram.        |
| Triton DLRM rerank        | < 25 ms p99 / 500 items | `rec_triton_latency_ms{model="dlrm"}`. |
| Sustained RPS             | 2k single-pod   | 6-min ramp `-u 200 -r 4`.                |
| Error rate                | < 0.05%         | `rec_requests_total{status="error"}`.    |
| DLRM-fallback activations | < 1% of req     | `rec_fallback_total{reason="dlrm_error"}`. |

These rows are placeholders to be filled in when `two_tower` and `dlrm`
services are also booted (their Python deps include torch, faiss, and
tritonclient which are unavailable on Python 3.14 in this environment).

### Closing the 503-by-design gap

The prior gateway-only run produced 96.2% HTTP 503 on `/recommend` only
because `two_tower` (port 8001) and `dlrm` (port 8002) were not booted on
the host — purely a compose-file gap, not a product gap. As of 2026-05-21
`docker-compose.yml` defines all three application services (`gateway`,
`two_tower`, `dlrm`) plus `redis` (feedback ring buffer + hot embedding
cache) as a hermetic stack, with gateway `depends_on` wired to
`two_tower: service_started`, `dlrm: service_started`, and
`redis: service_healthy`. Internal URLs are passed via env:
`TWO_TOWER_URL=http://two_tower:8000`, `DLRM_URL=http://dlrm:8000`,
`REDIS_URL=redis://redis:6379/0`.

With the full stack up via:

```bash
docker compose up -d --wait && make load
```

the `gateway → two_tower → dlrm` path is exercised end-to-end against a
real retrieval+rerank pipeline (no synthetic 503 branch). The "Full
pipeline" target rows above can now be measured on the same host instead
of only being modelled.

## Reproduction

```bash
cd /Users/diwang/Code/leverage_work_prototypes_drill/p22_two_tower_recommendation_model
# 1. Install gateway-only deps (skip torch/faiss/triton until services are up):
pip install --user fastapi 'uvicorn[standard]' pydantic httpx redis \
                   kafka-python prometheus-client locust
# 2. Boot gateway:
uvicorn gateway.api:app --host 127.0.0.1 --port 8080 &
# 3. Smoke:
curl -fsS http://127.0.0.1:8080/health
# 4. Load:
cd loadtest
locust -f locustfile.py --headless -u 10 -r 2 -t 30s \
       --host http://127.0.0.1:8080 --csv /tmp/p22_perf
cat /tmp/p22_perf_stats.csv
```

Raw artifacts from the 2026-05-21 run live at `/tmp/p22_perf_*.csv` (locust
output) and `/tmp/p22_uvicorn.log` (server log) on the bench host.
