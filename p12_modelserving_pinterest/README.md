Pinterest GPU Inference Prototype (Simulated)
=============================================

One-Screen Summary (10 lines max)
- Problem: CPU SMS path would see cost/latency balloon (up to ~40x) with modern recsys models.
- Change: Move serving to GPU then cut overhead: merge embedding lookups, 1 host→GPU copy, CUDA Graphs, larger batches/topology shift, CacheLib to offset cache loss.
- Result: Post reports P50 H2D copy ~10ms→sub-1ms; GPU >100x latency lift at large batches vs CPU; 77x bigger model at 30% lower latency and +20% throughput at neutral cost; +16% engagement.
- Lesson: Keep GPUs busy by killing kernel-launch + copy overhead and reshaping batching/topology.

What this repo is
- A runnable simulator in Python that mirrors the mechanisms described in the Pinterest GPU serving post.
- Models CPU baseline, naive GPU (many small ops + many copies), and optimized GPU (consolidated ops/copies + CUDA Graph replay for static shapes).
- Benchmark harness sweeps batch sizes and prints p50/p95 latencies to show the qualitative regimes.

Quickstart
- Run benchmark: `python3 pinterest_gpu_inference_sim.py`
- Adjust workload: edit `run_benchmark()` in pinterest_gpu_inference_sim.py (batch_sizes, features_per_item, dynamic shapes toggle).

Macro view (business → mental model → challenges)
- Business need: millisecond recsys inference; CPU path near limit; Transformers on CPU would cost/latency up to ~40x.
- Mental model: GPU is throughput-friendly only if you strip overhead—avoid hundreds of kernel launches and H2D copies; prefer static shapes for CUDA Graphs; make batches larger.
- Landscape: legacy CPU SMS with scatter-gather and dynamic batching; new GPU path consolidates ops/copies, uses CUDA Graphs, shifts topology (remove scatter-gather root), and adds CacheLib DRAM+SSD to recover cache capacity.
- Challenges: many small kernels, many copies, static-shape requirement for graphs, and batch-size needs that conflict with CPU-era scatter-gather.

Micro view (prototype + constraints)
- Prototype mirrors SMS-like path: hundreds of features, embedding lookup repeated per feature (raw-id→index then index→embedding), and host→GPU copies.
- Constraints encoded: per-feature ops (forces kernel-launch overhead), per-feature copies (forces consolidation), dynamic vs static shapes (enables/disables CUDA Graph replay), and batch-size sweep to show GPU sensitivity.
- SimParams lets you tweak relative overheads to see different regimes; values are illustrative (not from the post).

Benchmarking plan (implemented)
- Metrics: p50/p95 latency per path; copy overhead implicit in model; throughput proxy via latency trends.
- Workload: batch sizes sweep [1, 8, 32, 128, 512, 1024]; features_per_item default 400 (hundreds, per post).
- Modes: CPU baseline; naive GPU (many ops/copies, dynamic); optimized GPU (ops/copy consolidation + CUDA Graph replay when shapes static).

Sample run (python3 pinterest_gpu_inference_sim.py)
- batch | CPU p50/p95 | NaiveGPU p50/p95 | OptGPU p50/p95
-     1 |   1.03/1.05 |    9.65/9.68     |    0.27/0.30
-     8 |   1.17/1.19 |    9.93/9.96     |    0.55/0.58
-    32 |   1.65/1.67 |   10.90/10.92    |    1.52/1.54
-   128 |   3.57/3.59 |   14.76/14.78    |    5.38/5.40
-   512 |  11.25/11.27|   30.19/30.22    |   20.81/20.84
-  1024 |  21.49/21.51|   50.78/50.80    |   41.40/41.42
- Interpretation: naive GPU loses at small batches (launch + copy scheduling dominate); optimized GPU wins once batches grow because it removes many small ops/copies and replays via CUDA Graphs; CPU grows near-linearly with batch.

Files
- pinterest_gpu_inference_sim.py: Simulator and benchmark harness.

Flashcards (copy/paste ready)
- Problem: CPU serving would see ~40x cost/latency for modern recsys models.
- Why naive GPU lagged: too many small kernels + many cudaMemcpy calls; small serving batches amplify overhead.
- Embedding structure: raw ID→index then index→embedding per feature; repeated hundreds of times.
- Copy bottleneck: scheduling hundreds of cudaMemcpy calls dominates latency; fix by one consolidated buffer copy.
- CUDA Graph caveat: needs static shapes/layouts; pad or fix shapes to enable capture/replay.
- Topology shift: scatter-gather good for CPU small batches; GPU prefers larger batches, so root removal plus CacheLib DRAM+SSD to offset cache loss.
