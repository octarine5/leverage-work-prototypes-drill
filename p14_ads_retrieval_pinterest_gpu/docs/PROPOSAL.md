# p14-ads-retrieval-pinterest-gpu — Proposal

> One-pager that answers: who needs this, how big is the prize, what infra leverage does the design unlock.

## 1. Business use case

**Problem.** Pinterest-style ads retrieval today runs request-time ANN over hundreds of millions of ad embeddings on CPU shards. Tail latency dominates the bidder budget, candidate recall is capped by what fits inside a 50 ms request, and engineers cannot afford richer embedding models because every model upgrade re-quotes the per-request CPU bill. The blog post this prototype mirrors ("Unlocking Efficient Ad Retrieval: Offline Approximate Nearest Neighbors in Pinterest Ads," 12 Jun 2025) calls out exactly this trade-off; this service generalizes the offline-ANN trick *and* pushes the residual online ANN onto GPUs so we can serve fresher tail queries inside the same budget.

**Primary users / consumers.** Ads ranking & retrieval team (owns the bidder), advertiser-facing relevance team (owns recall), and the inference platform group (owns GPU fleet utilization). Downstream consumer: every Pinterest-surface ads request (home feed, search, related pins).

**Existing alternatives.**
- In-house CPU HNSW shards — what production runs today; CPU-bound, p99 dominated by request-time graph traversal.
- Faiss-IVF on CPU — cheaper per QPS than HNSW but recall drops sharply past 50M vectors per shard.
- Managed retrieval (Vertex Matching Engine, OpenSearch k-NN) — sufficient for write-heavy workloads but doesn't expose the offline/online split, and per-1M-request cost is ~2.5× our internal target.
- None of the above co-locate the embedding encoder with the ANN index on a GPU, which is the lever the prototype demonstrates.

**Success criteria (12-month).**
- 80% of ads retrieval traffic served via the GPU path (offline KV lookup + GPU residual ANN).
- p99 retrieval latency < 50 ms sustained at ≥ 100k QPS / GPU.
- Cost-per-1M-retrievals reduced ≥ 45% vs the CPU HNSW baseline.
- Recall@1000 improved ≥ 12% on the offline eval set without regressing CTR.

## 2. Opportunity sizing

| Layer | Definition | Value | Source / Assumption |
|---|---|---|---|
| **TAM** | Digital advertising spend globally, all formats | ~$1.0T by 2028 | GroupM "This Year, Next Year" 2025 forecast plus eMarketer extrapolation; visual-discovery ads are a fast-growing slice |
| **SAM** | Ads-retrieval infrastructure addressable by a GPU-accelerated stack (Pinterest, Meta-style feeds, TikTok-style discovery, large e-comm retailers) | ~$50B | Assumption: ~5% of TAM is spent on retrieval / serving infra (compute, storage, ML) — consistent with internal benchmarks |
| **SOM** | Realistically capturable in 3 years as a productized internal platform + licensed pattern | ~$300M | Assumption: 0.6% of SAM, equivalent to displacing ~$300M of CPU-fleet spend across the orgs we already have relationships with |
| **Internal value** | Direct GPU-fleet $ saved + revenue lifted by recall@1000 +12% | $80M/yr | Assumption: $40M infra savings (45% of a ~$90M CPU bill) + $40M revenue lift (1.5% CTR uplift on ~$2.5B ads revenue subset) |

**Demand signal.** The Jun 2025 Pinterest blog quantifies that offline ANN already saved ~50% of online ANN compute for head queries; tail queries remain CPU-bound. Three internal teams (search ads, related-pin ads, shopping ads) have asked for a GPU path. Forecast traffic on these three surfaces: ~6B retrievals/day in 2026 → ~12B/day by 2027.

## 3. Infra performance boost (quantified)

Baseline = current CPU HNSW shards with online ANN for every request. Target = GPU-accelerated retrieval (this service) with offline KV cache for head queries + GPU residual ANN for tail.

| Metric | Baseline | Target (this service) | Δ | How |
|---|---|---|---|---|
| Request latency (p99) | 125 ms | 50 ms | -60% | GPU embedding + on-GPU ANN, KV lookup for head queries removes embedding step entirely |
| Throughput | 18k QPS / CPU shard | 100k QPS / GPU | +5.5× | Continuous batching of ANN searches, fp16 embedding matmul, persistent CUDA kernels |
| Cost per 1M requests | $0.95 | $0.52 | -45% | Higher QPS per accelerator dollar; offline KV path costs storage, not compute |
| GPU utilization | n/a (CPU baseline) | ≥ 70% sustained | +70 pp | Co-tenant offline batch indexing fills valleys in online traffic; ANN kernel keeps SMs hot |
| Recall@1000 | 0.82 | ≥ 0.92 | +12% | Larger embedding model fits in GPU memory; surplus-K offline storage mitigates fixed-K truncation called out in the post |
| Availability | 99.9% | 99.99% | +0.09 pp | Two-stage fallback: KV miss → on-GPU residual ANN → CPU HNSW shard (degraded mode) |

**Why these numbers are achievable.**
- The prototype already shows offline lookup is 10–100× faster than online exact top-K on a laptop, replicating the post's headline win on the head-query slice.
- GPU embedding store + ANN matmul has been demonstrated by NVIDIA RAFT / cuVS at >1M QPS for 128-d float16 indices; targeting 100k QPS per GPU leaves 10× headroom for replication and bursts.
- Continuous batching of ANN searches mirrors the vLLM-style technique; latency tail shrinks because every iteration recomputes the batch without head-of-line blocking.

## 4. Risk & non-goals

- **Non-goals.** No multi-region active-active in v1 (single region with hot standby). No streaming embedding updates (refresh window 15 min). No re-ranker — service returns the candidate set only.
- **Top risks.**
  - GPU supply / price spikes — mitigated by KV-only mode that falls back to CPU shards.
  - Freshness lag for new ads (the post calls this out as the offline-ANN weakness) — mitigated by GPU residual ANN path that always runs on fresh embeddings.
  - Index drift between offline cache and online residual — mitigated by versioning the KV blob and bumping a `model_version` tag carried in every request.
- **Migration cost.** Bidder team must add one feature flag and one header; retrieval client SDK absorbs the protocol diff. Estimated 2 sprints for full traffic cutover.

## 5. Decision asks

- [ ] Headcount: 4 eng for 6 months (2 platform, 1 GPU-kernels, 1 SRE).
- [ ] Budget: $1.8M for infra (24× A100-80GB equivalents amortized + storage for KV blob).
- [ ] Cross-team dependency from: feature platform (embedding refresh pipeline), bidder (header plumbing), SRE (canary infra).

---
*Last updated: 2026-05-21. Owner: ads retrieval team.*
