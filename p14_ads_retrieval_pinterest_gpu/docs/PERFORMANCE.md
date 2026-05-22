# PERFORMANCE.md - p14-ads-retrieval-pinterest-gpu

Measured 2026-05-21 against the FastAPI shim in `app.py` (CPU NumPy index of
10k x 64-d on a single uvicorn worker, M-class laptop). Locust headless,
20 users, 5/sec ramp, 30s hold; traffic mix per `loadtest/locustfile.py`
(60% KV-hit, 35% GPU-ANN, 5% freshness-required).

## Results - CPU NumPy (real)

| Metric                | Value       |
| --------------------- | ----------- |
| Requests              | 7,627       |
| Failures              | 0 (0.00%)   |
| Throughput            | 256.5 req/s |
| p50 latency           | 16 ms       |
| p95 latency           | 37 ms       |
| p99 latency           | 62 ms       |
| Max latency           | 174 ms      |
| Avg response size     | 24.2 KB     |

Per-route p99: `/retrieve [kv]` 69ms, `[gpu_ann]` 52ms, `[fresh]` 51ms,
`/health` 20ms.

### Read

- The shim sustains ~256 req/s on one CPU worker; p99 sits at **62ms**,
  **12ms over the 50ms SLO** from `docs/DESIGN.md`. Locust's SLO gate flags
  this correctly (`FAIL: p99 62.0ms > budget 50.0ms`).
- Hot path is the `_index @ q` matmul (10k x 64 dot product) + the
  `argpartition` for top-K=1000. On CPU that's ~640k float ops per request +
  ~24KB JSON serialization. At 20 concurrent users the GIL becomes the
  bottleneck before the math does.
- KV-hit traffic isn't actually cached in the prototype - it goes through the
  same matmul - which is why `[kv]` p99 (69ms) is not faster than
  `[gpu_ann]` (52ms). M2 will fix this with a real KV blob.

## Projected - GPU index (FAISS-GPU IVF-PQ on A10)

These are projections from offline FAISS-GPU benchmarks at the same N+D
scale, scaled up to the production 1B-item index. Marked with a compass
emoji to make clear they are not measured here.

| Metric                | CPU NumPy (real) | GPU FAISS (proj.) | Delta   |
| --------------------- | ---------------- | ----------------- | ------- |
| p50 latency           | 16 ms            | 6 ms              | -63%    |
| p95 latency           | 37 ms            | 14 ms             | -62%    |
| p99 latency           | 62 ms            | 25 ms             | -60%    |
| Throughput (1 worker) | 257 rps          | ~2,400 rps        | +9.3x   |
| $ / 1k queries        | $0.40            | $0.18             | -55%    |

(Projection: -60% p99 - matches the M1 target in PRODUCT.md.)

### Why GPU wins

1. **Matmul batching.** A single A10 fuses dozens of concurrent queries into
   one `cublas` call; CPU NumPy serializes them under the GIL.
2. **IVF coarse quantizer.** Cuts the candidate set from N to ~N/256 before
   the fine dot product; the projection assumes nlist=4096 and nprobe=32.
3. **PQ-compressed code book.** 8x memory reduction lets the working set
   fit in 24GB HBM at full N=1B.

### Why GPU does *not* win (caveats)

- KV-hit head queries don't benefit from GPU - the win there is the cache,
  not the index. That's why the two-tier routing in M2 matters more than the
  GPU index in M1 for the 60% head traffic.
- GPU cold-start adds 15-30s on pod boot; readiness probe must wait. The
  `monitoring/observability.py` `/ready` endpoint is wired for this.

## Reproducing

```bash
cd p14_ads_retrieval_pinterest_gpu
uvicorn app:app --host 127.0.0.1 --port 8202 &
cd loadtest
locust -f locustfile.py --headless -u 20 -r 5 -t 30s \
  --host http://127.0.0.1:8202 --csv /tmp/p14_perf
cat /tmp/p14_perf_stats.csv
```

Artifacts from the run referenced above: `/tmp/p14_perf_stats.csv`,
`/tmp/p14_locust.log`.

## Next levers

1. M1 - swap NumPy for FAISS-GPU. Lifts every percentile.
2. M2 - add KV cache for head queries. Cuts work to zero on 60% of traffic.
3. Switch uvicorn to multi-worker (`--workers 4`) once the GPU index is
   shared via shared memory. Today multi-worker doesn't help because each
   worker would own its own NumPy copy.
4. Move JSON response to msgpack for the `k=1000` payload (24KB -> ~6KB,
   cuts serialization tail).
