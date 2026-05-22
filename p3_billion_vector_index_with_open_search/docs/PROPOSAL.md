# Billion-Scale Vector Index on OpenSearch — Proposal

> One-pager that answers: who needs this, how big is the prize, what infra leverage does the design unlock.

## 1. Business use case

**Problem.** Semantic search and retrieval over 1.5B+ items at ~400-dim vectors is hitting a wall on Lucene HNSW: limited ANN algorithm choice, no native GPU path, CPU-heavy index build that takes 12+ hours per refresh, and query p99 sitting around 250 ms — too slow for surface-time UX and feeds rerank stages. The retrieval team can't iterate on embeddings or scale to new corpora without an infra rebuild.

**Primary users / consumers.** Internal retrieval/recsys teams (feed, search, ads candidate generation), customer-support semantic lookup, and any product surface needing >1B-item KNN. Operators are the search platform team.

**Existing alternatives.** Lucene HNSW (current; rigid), Milvus / Pinecone / Weaviate (managed but external-network dependency, less control over ingest path), FAISS-on-bare-metal (fast but no clustered search/sharding/replication out of the box).

**Success criteria (12-month).** Query p99 < 120 ms at 2K QPS sustained; ingest wall-clock for full corpus rebuild < 3 h; index storage footprint cut >60% via `_source` + doc_values disabling; zero tail regressions on blue/green reindex.

## 2. Opportunity sizing

| Layer | Definition | Value | Source / Assumption |
|---|---|---|---|
| **TAM** | Vector search + semantic retrieval infra | $8B | IDC 2026 vector DB forecast, projecting ~$13B by 2028 |
| **SAM** | Large-scale (>100M-item) corpora needing self-hosted control | $1.8B | Top-100 platforms running ML retrieval at scale |
| **SOM** | 3-year realistic capture (internal + design-partner) | $40M | Internal serving cost saved + 1-2 design partners |
| **Internal value** | Retrieval infra cost + engagement lift | $25M/yr | 60% index storage savings on $20M, plus engagement-driven revenue from faster relevance iteration |

**Demand signal.** Feed retrieval, search retrieval, and ads candidate-gen teams have committed 70% of their retrieval traffic for migration once query p99 is under 150 ms.

## 3. Infra performance boost (quantified)

Baseline = Lucene HNSW on current OpenSearch cluster.

| Metric | Baseline | Target (this service) | Δ | How |
|---|---|---|---|---|
| Query p99 | 250 ms | <120 ms | -52% | FAISS path + shard/node symmetry + replicas |
| Ingest wall-clock (full rebuild) | 12 h | 2.5 h | -79% | Spark bulk + `index_thread_qty` tuning + reduced refresh churn |
| Index size | 11 TB | 4 TB | -64% | Disable `_source` + doc_values where unused |
| Saturated QPS | 2k | 10k | +5x | Replicas + memory-fit KNN graph |
| Cost per 1M queries | $0.80 | $0.30 | -63% | Higher utilization, smaller index, FAISS reuse |
| Availability during reindex | 95% (degraded) | 99.9% | + | Blue/green index swap |

**Why these numbers are achievable.**
- KNN graph that fits in memory avoids the I/O cliff at the page-cache boundary; replicas amortize tail latency across nodes.
- Disabling `_source` and unused doc_values is a known 60-70% storage savings on vector-heavy indices.
- Spark bulk ingest with tuned `index_thread_qty` (and reduced refresh/flush/merge churn) is what got Uber from 12h to 2.5h on the same hardware class.

## 4. Risk & non-goals

- **Non-goals.** No real-time updates (corpus is rebuilt nightly with blue/green); no cross-region replication in v1; no multi-tenant per-shard isolation beyond OS namespacing.
- **Top risks.** Memory-fit cliff if vector count grows faster than RAM budget; CSS (cluster state sync) saturation at very high shard counts; FAISS upgrade compatibility.
- **Migration cost.** ~3 weeks per consumer team to switch endpoints + retest recall; double-write window during cutover.

## 5. Decision asks

- [ ] Headcount: 4 eng for 9 months (2 search infra, 1 ML embedding, 1 SRE).
- [ ] Budget: $1.5M for OpenSearch cluster expansion + Spark ingest capacity.
- [ ] Cross-team dependency from: embedding owners (model versioning), recsys consumers, storage team.

---
*Last updated: 2026-05-21. Owner: Search Platform / Vector Retrieval.*
