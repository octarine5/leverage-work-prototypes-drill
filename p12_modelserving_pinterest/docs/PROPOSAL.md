# Pinterest-Style GPU Inference Serving — Proposal

> One-pager that answers: who needs this, how big is the prize, what infra leverage does the design unlock.

## 1. Business use case

**Problem.** Modern recsys models (Transformer-based ranking, multi-task) are infeasible on CPU — projected ~40x cost/latency blow-up if we stay. Naive GPU port loses to CPU at small batches because of kernel-launch and host-to-device copy overhead; even on GPU we're idle ~70% of the time. We need a serving stack where GPUs are saturated, copy/launch overhead is gone, and we can run 77x bigger models at 30% lower latency.

**Primary users / consumers.** Internal recsys teams (home feed ranking, search ranking, ads candidate-gen ranking, related-pins). Operators are the model serving / GPU platform team.

**Existing alternatives.** Current CPU SMS path (limit), Triton Server (good general-purpose but doesn't do our consolidation pattern out of the box), Ray Serve (no GPU-graph capture), TorchServe (kernel-launch-heavy).

**Success criteria (12-month).** Inference p99 < 50 ms at large batches; H2D copy p50 sub-1 ms (vs ~10 ms baseline); >100x latency lift over CPU at large batches; +16% engagement from larger-model deployment; +20% throughput at neutral GPU cost.

## 2. Opportunity sizing

| Layer | Definition | Value | Source / Assumption |
|---|---|---|---|
| **TAM** | Model serving / inference infra | $20B | 2026 inference infra forecast (IDC) |
| **SAM** | Large recsys-shaped self-hosted serving | $4B | Top platforms running >1B daily inferences |
| **SOM** | 3-year capture | $50M | Internal serving cost reduction + 1 design partner |
| **Internal value** | Engagement lift + GPU cost | $30M/yr | $12M GPU consolidation + $18M engagement-driven revenue |

**Demand signal.** Home, search, ads, related-pins all on the migration list; combined inference volume >5B/day.

## 3. Infra performance boost (quantified)

Baseline = CPU SMS with scatter-gather + naive GPU port (many kernels, many copies, dynamic shapes).

| Metric | Baseline (CPU) | Target (this service, opt GPU) | Δ | How |
|---|---|---|---|---|
| Inference p99 | ~40 ms (CPU @ moderate batch) | < 50 ms (opt GPU @ 1024 batch) | + (>100x at scale) | Merged embedding lookups, 1 copy, CUDA Graphs |
| H2D copy p50 | ~10 ms | < 1 ms | -90% | Consolidated single host→GPU copy |
| Model size at neutral cost | 1x | 77x | +77x | GPU + cache lib offset |
| Engagement lift | 0% | +16% | + | Bigger model deployable |
| Throughput at neutral cost | 1x | +20% | + | GPU saturation |
| Model load time | minutes | < 30 s | -75% | Static shapes + cached graphs |

**Why these numbers are achievable.**
- Merging hundreds of per-feature embedding ops into a consolidated kernel removes the dominant launch overhead.
- Single host→GPU copy of a packed buffer beats hundreds of `cudaMemcpy` calls.
- CUDA Graph capture/replay needs static shapes, which we get by padding to fixed dims.
- CacheLib (DRAM+SSD) offsets the cache-capacity loss from topology shift away from scatter-gather.

## 4. Risk & non-goals

- **Non-goals.** Not a training platform; not LLM serving (different shape — see other prototypes); no multi-region failover in v1.
- **Top risks.** Static-shape requirement forces padding that wastes flops on small requests; CUDA Graph capture brittleness across driver/lib upgrades; CacheLib operational lift.
- **Migration cost.** ~2-3 months per consumer team to refactor model for static shapes + revalidate metrics.

## 5. Decision asks

- [ ] Headcount: 8 eng for 12 months (kernel, serving, CacheLib, SRE).
- [ ] Budget: $6M for GPU fleet expansion + SSD/DRAM cache tier.
- [ ] Cross-team dependency from: model authors, feature platform, network/topology.

---
*Last updated: 2026-05-21. Owner: Model Serving / GPU Platform.*
