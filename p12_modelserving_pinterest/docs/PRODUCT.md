# Pinterest-Style GPU Inference Serving — Product Doc

Companion to `PROPOSAL.md` and `DESIGN.md`. PROPOSAL answers "should we build";
DESIGN answers "how it runs"; this answers "who needs what, when, and how do we
know it worked."

## 1. Personas

### 1.1 ML inference engineer — "Priya"

- **Job to be done.** Ship a recsys ranking model to GPU and keep p99 under
  budget without rewriting the model.
- **Day in the life.** Trains in PyTorch; hands the artifact to the serving
  team; iterates on feature schemas weekly; gets paged when the rerank stage
  blows the 150 ms downstream budget.
- **Pain today.** Naive GPU port is *slower* than CPU at small batches because
  hundreds of per-feature kernel launches dominate. CUDA Graphs sound great but
  break the moment a tensor shape changes. No good profiling story across the
  fused embedding pack.
- **What we give.** `POST /v1/models/{id}/load` with a static-shape contract;
  fused embedding pack hides the kernel-launch cost; per-model `stats` endpoint
  that exposes H2D copy p50 and graph-replay hit rate.
- **Wins when.** p99 < 50 ms at batch=128 sustained for 7 days; she can swap
  features without a kernel rebuild more than 1x / quarter.

### 1.2 GPU SRE — "Marcus"

- **Job to be done.** Keep GPU fleet healthy at ≥70% utilization, page on
  saturation, recover from driver upgrades without losing CUDA Graph captures.
- **Day in the life.** Watches `nvidia_gpu_utilization`, `inference_seconds`,
  `h2d_copy_seconds`, queue-depth gauges; runs canary rollouts; owns the model
  load path and capacity planning.
- **Pain today.** GPUs idle ~70% in baseline; CUDA Graph capture fragility
  across driver upgrades silently breaks tail latency; no single dashboard for
  copy-vs-compute-vs-launch breakdown.
- **What we give.** Prometheus scrape at `/metrics` with the SLO-tier metrics
  from `DESIGN.md §1`; `/health` + `/ready`; documented capture/replay model so
  driver-pin policy is explicit.
- **Wins when.** Sustained GPU util ≥70% across the fleet for a month with no
  page on `h2d_copy_seconds`.

### 1.3 FinOps partner — "Renee"

- **Job to be done.** Hold $/1M-inferences under target while inference volume
  grows ~3x YoY; defend GPU spend to finance.
- **Day in the life.** Lives in cost dashboards; negotiates GPU reservations;
  challenges over-provisioning; signs off on capacity asks.
- **Pain today.** No throughput-per-GPU-dollar metric; can't tell whether a
  team's regression is model-size growth or serving-stack waste; CacheLib
  storage spend uncorrelated to inference savings.
- **What we give.** `$ / 1M inferences` exposed on the stats endpoint; cost
  attribution per `model_id`; the consolidation thesis (77x model size at
  neutral cost) backed by the simulated benchmark in `pinterest_gpu_inference_sim.py`.
- **Wins when.** $/1M-inferences trends down quarter-over-quarter while
  engagement lift holds.

## 2. Value proposition (one line per persona)

| Persona | Value | Proof point |
|---|---|---|
| Priya (ML eng) | "GPU serving I can actually meet SLO on, without rewriting the model." | p99 < 50 ms at batch=128; fused pack hides launch overhead |
| Marcus (GPU SRE) | "GPUs ≥70% utilized, copy/launch invisible on the dashboard." | H2D p50 < 1 ms; graph-replay hit rate visible |
| Renee (FinOps) | "More model, same dollars; cost attribution per model." | 77x model size at neutral cost; $/1M < $0.40 |

## 3. Use cases (top 5)

1. **Home-feed ranking** — primary driver; high QPS, tight tail-latency budget.
2. **Search ranking** — bursty traffic; benefits from batching window tuning.
3. **Ads candidate-gen ranking** — sensitive to throughput-per-dollar.
4. **Related-pins** — large embedding tables; primary beneficiary of CacheLib.
5. **A/B candidate scoring** — shadow traffic; needs fast model load.

## 4. Non-goals

- LLM serving (covered by `p19_model_serving_llm_serving`).
- Training platform (`p21_model_training_platform`).
- Multi-region failover in v1.

## 5. Adoption plan

- **0-3 mo.** Home-feed ranking team integrates; we baseline CPU vs opt-GPU.
- **3-6 mo.** Search + related-pins migrate; CacheLib enabled for big tables.
- **6-12 mo.** Ads migrates; FinOps reporting wired into quarterly review.

## 6. Success metrics (rollup)

- 4 of 4 consumer teams on opt-GPU within 12 months.
- p99 SLO held ≥99% of the time across rolled-out models.
- $/1M-inferences < $0.40 fleet-wide.
- +16% engagement attributable to larger-model deployments.

---
*Last updated: 2026-05-21. Owner: Model Serving / GPU Platform.*
