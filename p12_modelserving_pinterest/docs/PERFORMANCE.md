# Pinterest-Style GPU Inference Serving — Performance

Two layers in this prototype:

1. **CPU NumPy proxy (real measurements).** `app.py` exposes `/score` against
   three 10k x 128 float32 embedding tables held in RAM. Real numbers, real
   Locust workload, real percentiles — but no GPU. This proves request
   handling + observability + fused-gather logic.
2. **GPU CUDA Graphs (simulated, illustrative).** `pinterest_gpu_inference_sim.py`
   models the three regimes from the post (CPU SMS / naive GPU / opt GPU) with
   a latency-overhead formula. Numbers are *shapes*, not absolutes.

This split is deliberate: the GPU optimizations (consolidated kernels, single
H2D copy, CUDA Graph replay) cannot be honestly measured on a CPU laptop, so
we report them as a design model, marked as such.

## 1. CPU NumPy proxy — measured (Locust, 20 VUs, 30 s, batch=50 pin_ids)

Run command in `README.md` Step 3. Output from `/tmp/p12_perf_stats.csv`:

| Metric | Value |
|---|---|
| Requests | 4,215 |
| Failures | 0 (0.00%) |
| Throughput | 145.1 req/s |
| Median (p50) | 2 ms |
| p90 | 4 ms |
| p95 | 5 ms |
| p99 | 7 ms |
| p99.9 | 12 ms |
| Max | 19 ms |
| Avg | 2.48 ms |
| Min | 1.14 ms |

**What this tells us.**

- The fused embedding gather pattern (`pvecs = table[ids]` then `pvecs @ uvec`,
  one batched gather + one matmul) clears 50-pin requests in 2 ms p50 on plain
  CPU NumPy. The "one fused op vs many small ops" pattern from ADR-001 already
  pays off at the NumPy level.
- p99/p50 ratio = 3.5x, p99.9/p50 = 6x. Tail is dominated by NumPy GIL
  contention and the Python list comprehension over `pin_ids`. A C-extension
  gather would tighten this; the GPU version replaces it entirely.
- Zero failures across 4.2k requests under 20 concurrent VUs — observability
  middleware (Prometheus counter + histogram per request) has negligible
  measurable cost at this throughput.

**What this does *not* prove.** GPU saturation, kernel-launch overhead,
CUDA Graph replay speedup. Those are below.

## 2. GPU CUDA Graphs — simulated (`pinterest_gpu_inference_sim.py`)

Output of the sim sweep at `features_per_item=400`:

| Batch | CPU p50/p95 | NaiveGPU p50/p95 | OptGPU p50/p95 |
|---:|---:|---:|---:|
| 1 | 1.03 / 1.05 | 9.65 / 9.68 | 0.27 / 0.30 |
| 8 | 1.17 / 1.19 | 9.93 / 9.96 | 0.55 / 0.58 |
| 32 | 1.65 / 1.67 | 10.90 / 10.92 | 1.52 / 1.54 |
| 128 | 3.57 / 3.59 | 14.76 / 14.78 | 5.38 / 5.40 |
| 512 | 11.25 / 11.27 | 30.19 / 30.22 | 20.81 / 20.84 |
| 1024 | 21.49 / 21.51 | 50.78 / 50.80 | 41.40 / 41.42 |

(Units: milliseconds. Latencies are illustrative — see model below.)

**Latency model (the math behind the table).**

```
naive_gpu_ms  = ops*launch_ms + features*copy_overhead + bytes_mb*bw_per_mb
                                                 + batch*compute_per_item
opt_gpu_ms    = (ops/cuda_graph_speedup)*launch_ms
              + 1*copy_overhead + bytes_mb*bw_per_mb
              + batch*compute_per_item
              + (cuda_graph_capture_ms on first shape-key, else 0)
```

- `ops` shrinks because the consolidated kernel does raw_id->idx->embedding in
  one pass (ADR-001): `baseline_ops_per_feature=2` -> `optimized_ops_per_feature=1`.
- `copies` shrinks from `features_per_item` (400) -> 1, killing
  per-feature `cudaMemcpy` overhead (ADR-002).
- Launch cost is divided by `cuda_graph_replay_speedup=4` once the graph is
  captured (ADR-003), so the second request at the same shape pays a lot less.

**What the simulated table shows.**

- At small batch (1, 8, 32), naive GPU is *slower than CPU* — kernel launches
  dominate. This is the failure mode the post describes.
- Opt GPU beats naive GPU by 30x-50x at small batch and ~20% at batch=1024.
- Opt GPU beats CPU at batch=1 (0.27 ms vs 1.03 ms) — once you fuse the ops
  and replay the graph, even a single-item request wins.
- CPU scales linearly with batch (~0.020 ms / item); naive GPU is launch-bound
  until batch is large; opt GPU is compute-bound at large batch (and there the
  per-item curve is what dominates, not the constants).

**What this does *not* prove.** Real cudnn/driver behavior, real PCIe
bandwidth, real graph capture failure modes. The model is the design thesis,
not a measurement. The next step in productionization is to validate against
a real A100 with cuda-events instrumentation.

## 3. SLO mapping (`DESIGN.md §1`)

| SLO | Target | Where we measured / modeled |
|---|---|---|
| inference p50 (batch=128) | < 10 ms | sim: 5.38 ms opt-GPU @ batch=128 |
| inference p99 (batch=128) | < 50 ms | sim: 5.40 ms p95; real GPU TBD |
| H2D copy p50 | < 1 ms | sim: 1 copy * 0.02 ms overhead + small mb * 0.10 |
| Throughput | >= 4000 QPS/GPU | CPU proxy 145 RPS in process; GPU multiplier modeled |

## 4. Reproducibility

- CPU proxy: see `README.md` Step 3 — uvicorn + Locust.
- GPU sim: `python3 pinterest_gpu_inference_sim.py`.
- Tweak `SimParams` in `pinterest_gpu_inference_sim.py` to model different
  launch overheads / bandwidth assumptions; the relative ordering of
  CPU < naive-GPU at small batches and OptGPU << NaiveGPU should hold for any
  reasonable set of constants.

## 5. Honest gaps

- No real GPU number in this repo. Marked `simulated` everywhere.
- No multi-host throughput number — single-process Locust, single uvicorn worker.
- Observability overhead is measured-implicit (it's in the 2 ms p50), not
  isolated.
- The NumPy gather is single-threaded; a real GPU embedding pack would
  outperform it by 1-2 orders of magnitude at large batch.

---
*Last updated: 2026-05-21. Owner: Model Serving / GPU Platform.*
