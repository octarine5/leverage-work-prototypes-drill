# PRODUCT — Billion-Scale Vector Index on OpenSearch

Companion to `PROPOSAL.md` and `DESIGN.md`. This doc captures **personas, jobs-to-be-done, features, and success criteria** for the productized form of the prototype (`app.py` + `uber_opensearch_vector_tuning_sim.py`). The prototype is a 50k-row NumPy proxy; everything below is scoped to the billion-vector OpenSearch + FAISS target.

## 1. Problem statement

Teams owning embeddings (ads, ML platform, search) need a **shared k-NN retrieval layer** that returns the top-K nearest vectors over ≥1B documents in <120 ms p99, at ≥10k QPS, with recall@10 ≥ 0.95 vs brute-force. Today each team rolls its own (FAISS-on-VM, Pinecone trials, raw OpenSearch defaults), each missing one of: scale, p99, recall, or cost. The goal is a single tuned tier that absorbs these workloads.

## 2. Personas

| Persona | Primary need | Pain today | "Definition of delight" |
|---|---|---|---|
| **Search platform engineer** (owns the cluster) | Operate one index for many tenants; tune shards/replicas/refresh; perform safe rollouts. | OpenSearch defaults give 12h ingest + 250 ms p99; tuning knobs are buried; rebuilds risk downtime. | Knob playbook + blue/green index swap + dashboards make a tuning change a 15-minute, reversible operation. |
| **ML engineer training embeddings** (consumer-producer) | Push fresh vectors after each training run; verify recall didn't regress; roll back fast. | Has to coordinate manually with platform; recall checks are ad-hoc; rebuild takes overnight. | Self-serve `/v1/index/bulk` + `/v1/index/swap` + automatic recall@10 gate against a held-out set. |
| **SRE** (on-call) | Defend p99/availability; respond to memory-fit cliff or merge storms. | No clear SLO; metrics scattered; "vector search is slow" has 5 possible root causes. | One dashboard with the four killer signals (heap fit, segment count, p99, merge backlog) and runbooks per alert. |

## 3. Jobs-to-be-done

| Job | Trigger | Done-when | Today's friction |
|---|---|---|---|
| Search a vector | User query arrives | Top-K returned in <120 ms p99 with recall ≥0.95 | Heap miss → 20 s; oversharding → tail latency. |
| Batch search | Offline rerank job | 10k-query batch returns in <30 s | No batch API; loops single calls. |
| Swap index | New embedding version trained | Alias points to new index, traffic shifted, old index retained 24 h | Manual `_aliases` calls, no audit, no rollback button. |
| Ingest bulk | New embeddings ready | 1.5B docs indexed in <3 h | Default refresh/flush settings → 12 h. |
| Diagnose slow p99 | Alert fires | Root cause identified in <10 min | Logs only; no per-segment / per-shard view. |

## 4. Feature inventory

| Feature | Surface in prototype | Productized form | Priority |
|---|---|---|---|
| **Vector search** (`/search` → `/v1/knn/search`) | NumPy `argpartition` over 50k×64 | FAISS HNSW per shard, OpenSearch coordinator fan-out, K up to 200 | P0 |
| **Batch search** (new) | not yet | `POST /v1/knn/search/batch` — single round-trip for ≤1k queries; saturates shard parallelism better than N serial calls | P0 |
| **Index swap** (`/v1/index/swap`) | absent | Alias flip with two-phase: warm new index → flip alias → drain old (kept 24 h for rollback) | P0 |
| Bulk ingest | absent | `POST /v1/index/bulk` NDJSON, Spark-driven 400-partition fan-in | P0 |
| Recall gate | absent | Pre-swap eval on held-out 10k queries; block swap if recall@10 < 0.95 | P1 |
| Per-tenant filtering | absent | OS DSL filter subset (`term`, `range`); pushdown before k-NN where possible | P1 |
| Index stats | `/status` | `/v1/index/{name}/stats` — heap %, segments, merge backlog, doc count | P0 |
| Observability | `/metrics` via `observability.py` | Prometheus + Grafana; tracing optional | P0 |

## 5. Success criteria (90-day post-launch)

- ≥3 internal tenants migrated off bespoke FAISS-on-VM.
- p99 ≤ 120 ms sustained at ≥10k QPS during ML-trigger spikes.
- Zero P0/P1 from index swaps (audit table shows >20 swaps).
- $/1M queries ≤ $0.30 (vs ~$0.90 on per-team FAISS-on-VM with idle nodes).
- Ingest wall-clock: full rebuild ≤ 3 h, incremental ≤ 5 min.

## 6. Out of scope (for v1)

- Cross-region replication of vectors (one region, multi-AZ only).
- Multi-vector documents (single embedding per doc).
- Online (per-event) recall evaluation — held-out batch only.
- GPU shard backends (CPU-only HNSW; FAISS-IVF-PQ optional in v2).

## 7. Pricing / costing model (internal)

| Cost driver | Driver | Approx $/month (current) |
|---|---|---|
| Coordinator/data nodes | 100 × r6gd.4xlarge | $42k |
| Storage (4 TB after `_source`/doc_values off) | EBS gp3 + replicas×2 | $3k |
| Ingest Spark | 400-partition nightly | $1.5k |
| Total / 1B docs / month | | ~$46.5k |

(Numbers illustrative; replace at productization.)

## 8. Open product questions

1. Do tenants need per-namespace recall SLOs, or one shared SLO?
2. Is FAISS-IVF-PQ acceptable to halve memory at the cost of ~3 pp recall?
3. Should batch search be sync or job-based (>1k queries)?
4. Who owns embedding schema-version negotiation — the platform or each ML team?
