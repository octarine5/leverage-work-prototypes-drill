# p22-two-tower-recsys — Proposal

> One-pager that answers: who needs this, how big is the prize, what infra leverage does the design unlock.

## 1. Business use case

**Problem.** Modern recommendation surfaces (feed, search, ads, "you may also like") must score millions of candidate items per request inside a 50 ms budget. Doing this with a single monolithic ranker is computationally infeasible above ~10k items; teams end up hand-rolling shard-and-merge retrieval that diverges across products and is impossible to tune end-to-end. This service ships a hardened **two-tower retrieval + DLRM rerank** pipeline with shared infra (Triton, Faiss, Redis, Kafka feedback) so product teams stop reinventing the lower half of the stack.

**Primary users / consumers.** Internal recommendation, search, and ads teams; downstream personalization services that need top-K candidate lists in <30 ms. External API consumers (marketplace partners) call the same gateway through nginx.

**Existing alternatives.** In-house Elasticsearch-based retrieval (poor semantic match, ~80 ms p99); single-stage gradient-boosted rankers (capped at ~10k items, expensive at scale); managed offerings like Vertex Matching Engine (per-query cost, no rerank, weak feedback loop). None bundle retrieval, rerank, online feature store, and impression logging behind a single SLO-bound API.

**Success criteria (12-month).** 70%+ of internal recommendation traffic served via this platform; candidate retrieval p99 < 30 ms sustained at ≥10k QPS; recall@1000 ≥ 0.9 vs offline ground truth; cost per 1M recommendations reduced 40% vs the Elasticsearch baseline.

## 2. Opportunity sizing

| Layer | Definition | Value | Source / Assumption |
|---|---|---|---|
| **TAM** | Total addressable recommendation infrastructure market by 2028 | $25B | IDC + Gartner forecasts on ML serving + personalization platforms; ~30% CAGR off 2024 base |
| **SAM** | Two-tower / dense-retrieval serving stack subset | $5B | ~20% of TAM (large web/e-comm/streaming operators running their own retrieval) |
| **SOM** | Realistically capturable in 3 years | $40M | Internal + 2-3 design partners × ~$10–15M/yr per heavy user, ramped over 3 years |
| **Internal value** | Eng-hours saved + infra cost avoided + revenue lift | $8M/yr | 12 FTE saved across teams (@ $300k = $3.6M) + 35% infra cost reduction (~$2.4M) + 0.5% conversion lift on $400M GMV (~$2M) |

**Demand signal.** Three internal teams (feed, search, ads) already prototyping; recommendation team forecasts 12B candidate-retrieval requests/month by Q4 2026; design-partner pipeline of 2 external customers in legal review.

## 3. Infra performance boost (quantified)

Baseline = Elasticsearch BM25 retrieval + in-process GBM reranker. Target = this service.

| Metric | Baseline | Target (this service) | Δ | How |
|---|---|---|---|---|
| Candidate-retrieval p99 latency | 80 ms | <30 ms | -62% | Faiss IVF-PQ ANN index in-memory + Triton-served user tower with embedding cache (5-min TTL) |
| End-to-end p99 (retrieve + rerank) | 180 ms | <80 ms | -55% | Two-stage cuts rank-input from 2M → 500 items; DLRM batched on Triton GPU |
| Throughput | 2k QPS | ≥10k QPS | +5× | Stateless gateway + horizontal scale; Triton dynamic batching on user + item towers |
| Cost per 1M recommendations | $4.20 | $2.50 | -40% | Embedding cache (60–80% hit rate), GPU sharing via Triton, no per-query Vertex fees |
| Recall@1000 (vs full scoring) | 0.78 | ≥0.90 | +12 pp | Two-tower with in-batch negatives + hard-negative mining beats BM25 semantic gap |
| Embedding refresh lag | 24 h (batch) | <60 s | -99.9% | Streaming Kafka feedback loop → incremental index rebuild + hot-swap |
| Availability | 99.5% | 99.95% | +0.45 pp | Graceful degradation: DLRM down → two-tower scores; Triton down → cached embeddings + Faiss-only path |

**Why these numbers are achievable.** (a) Faiss IVF-PQ on a 10M-item corpus benchmarks at <5 ms search on a single c5.4xlarge — published baseline. (b) Embedding cache hit rate is ~70% on Pinterest-published data because user features change slowly; we adopt the same TTL. (c) Two-stage retrieval is the established pattern (YouTube, Pinterest, Meta) — first stage drops candidate count by ~4 orders of magnitude before the expensive ranker runs.

## 4. Risk & non-goals

- **Non-goals.** No streaming online learning in v1 (incremental index refresh only). No cross-region active-active (single-region with stand-by replica). No GPU autoscaling — fixed Triton fleet sized for peak.
- **Top risks.** (1) Faiss index rebuild memory spike during hot-swap; mitigation = double-buffering with ~2× peak RAM allocation. (2) Embedding cache stampede on user-feature change; mitigation = jittered TTL + request coalescing. (3) Triton GPU saturation under burst; mitigation = circuit breaker + cached-embedding fallback path already wired.
- **Migration cost.** 1 sprint per consuming team to swap from Elasticsearch client → gateway HTTP API; protobuf shim provided for legacy callers.

## 5. Decision asks

- [ ] Headcount: 4 eng for 6 months (2 serving, 1 ML, 1 platform).
- [ ] Budget: $480k for infra (GPU fleet for Triton + Redis cluster + Kafka MSK).
- [ ] Cross-team dependency from: data platform (feature store contract), ML platform (model registry handoff).

---
*Last updated: 2026-05-21. Owner: Recommendation Platform.*
