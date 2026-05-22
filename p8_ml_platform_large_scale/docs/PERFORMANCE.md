# PERFORMANCE — Michelangelo-Style ML Platform Prototype

Numbers measured against the in-memory FastAPI shim in `app.py`. The
extrapolation column applies the same shape to a production Michelangelo
deployment (multi-tenant serving container, Cassandra feature store, GPU
inference fleet).

## Measured (real)

Single uvicorn worker on 127.0.0.1:8406, Locust headless, 20 concurrent
users, 5/s spawn, 30 s run, mac laptop.

| Metric | /predict | /models | Aggregate |
|---|---|---|---|
| Requests | 3,866 | 408 | 4,274 |
| Failures | 0 | 0 | 0 |
| RPS | 133.0 | 14.0 | 147.1 |
| p50 latency | 2 ms | 2 ms | 2 ms |
| p95 latency | 4 ms | 3 ms | 4 ms |
| p99 latency | 6 ms | 5 ms | 6 ms |
| p99.9 latency | 12 ms | 6 ms | 12 ms |
| Max latency | 19 ms | 6 ms | 19 ms |
| Avg payload | 81 B | 117 B | 84 B |

**Why these numbers:** `/predict` is a dict lookup + a `hash()` — bound by
uvicorn/asyncio overhead, not by model math. The middleware histogram
(`http_request_duration_seconds`) adds ~0.1 ms; observable in `/metrics`.
Locust wait_time is 50-200 ms so a single user can't drive more than ~7
RPS; aggregate is gated by the 20-user pool, not the server.

## Extrapolation (production Michelangelo — design target, not measured)

| Layer | Prototype (real) | Production (design target) | Driver of the gap |
|---|---|---|---|
| Inference p50 | 2 ms | < 5 ms | GPU batch + Triton |
| Inference p99 | 6 ms | < 30 ms | Cassandra fetch RTT + GPU tail |
| Per-box RPS | ~150 | ≥ 800 sustained | gunicorn workers, async feature fetch, batch inference |
| Feature fetch | dict lookup, ~0 ms | Cassandra GET, ~1-3 ms p99 | network + KV server |
| Train/serve parity | trivial (one process) | < 1 violation/mo | DSL compiled both sides, sampled diff probe |
| GPU utilisation | n/a | ≥ 70% sustained | multi-tenant batching, model packing per GPU |
| Cost / 1M inferences | n/a | < $0.50 | serving$ + KV$ |
| Tag flip (canary→stable) | dict reassignment | O(ms) registry write | tag is a Postgres row, propagated via Kafka |

## Bottlenecks observed in the prototype

1. **Single-worker uvicorn.** All requests serialise through one event loop.
   Production: gunicorn with `(2 × CPU + 1)` workers per pod.
2. **No batching.** Each `/predict` is one request → one score. Production
   serving container coalesces concurrent requests into batches sized to the
   model's optimal GPU throughput.
3. **In-memory feature store.** Real path is a Cassandra GET; expect
   1-3 ms p99 added per fetch, and a feature-fetch cache hit rate target
   of > 90% (Caffeine/process-local LRU in front of Cassandra).
4. **No tracing on this run.** `OTEL_EXPORTER_OTLP_ENDPOINT` was unset, so
   the middleware no-ops on spans. Production runs with OTLP wired to a
   collector + tail-based sampling.

## What the numbers tell us about the design

The shim hits p99=6ms with a single worker because feature fetch and scoring
are both O(1) memory ops. That is the *floor* — any production p99 > ~30 ms
is dominated by feature-fetch RTT and GPU tail, not by the framework. The
design's main throughput knob is therefore not "more Python workers" but
"more batching + a hotter feature cache." This matches the Michelangelo
paper's emphasis on the feature-store fetch path as the lever.

## Reproduce

```bash
cd /Users/diwang/Code/leverage_work_prototypes_drill/p8_ml_platform_large_scale
python3 -m uvicorn app:app --host 127.0.0.1 --port 8406 &
sleep 3
python3 -m locust -f /tmp/p8_locustfile.py --headless -u 20 -r 5 -t 30s \
    --host http://127.0.0.1:8406 --csv /tmp/p8_perf
cat /tmp/p8_perf_stats.csv
```

Tag legend: numbers without a marker are measured on this prototype; rows
under "Extrapolation" are design targets for a production Michelangelo
deployment and are not measured here.
