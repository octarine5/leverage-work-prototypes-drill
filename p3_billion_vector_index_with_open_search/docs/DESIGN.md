# Billion-Scale Vector Index on OpenSearch — Design Doc

Status: design prototype; productionization scaffolding deferred.
Companion to `PROPOSAL.md`. Covers the four engineering anchors:
**(1) Service KPIs** · **(2) Interface** · **(3) Modules** · **(4) Key design decisions**.

## 1. Service KPIs (SLOs / SLIs)

| Tier | Metric | Target | Measurement | Error budget | Alert at |
|---|---|---|---|---|---|
| Latency | query p50 | < 40 ms | OS `took` percentile | — | p50 > 80 ms 5m |
| Latency | query p99 | < 120 ms | OS `took` percentile | 0.1% queries | p99 > 150 ms 10m |
| Throughput | sustained QPS | ≥ 10k | client-side QPS counter | — | < 8k for 10m |
| Quality | recall@10 vs brute-force | ≥ 0.95 | weekly eval on 10k held-out queries | 1% | < 0.92 |
| Ingest | full rebuild wall-clock | < 3 h | rebuild job duration | — | > 4 h |
| Cost | $ / 1M queries | < $0.30 | (compute$ + storage$) / queries | — | > $0.45 / day |
| Availability | success rate | ≥ 99.9% | `1 - 5xx_rate` | 43 min/mo | < 99.5% 5m |

**SLO derivation.** p99<120ms anchored on feed/search rerank budget (full p99 budget ~200ms; retrieval slice ~120ms). Recall@10≥0.95 is the minimum below which downstream rerankers lose AUC. Ingest <3h matches a nightly refresh + morning blue/green swap window.

## 2. Interface

### 2.1 REST API (sketch from `uber_opensearch_vector_tuning_sim.py`)

| Method | Path | Purpose | Request | Response | Errors |
|---|---|---|---|---|---|
| GET | `/health` | Liveness | — | `{"status":"ok"}` | 503 |
| POST | `/v1/knn/search` | KNN query | `{vector: float[400], k: int, filter: {...}}` | `{hits: [{id, score, meta}], took_ms}` | 400, 5xx |
| POST | `/v1/index/bulk` | Bulk ingest | NDJSON `{id, vector, meta}` | `{indexed, errors}` | 4xx |
| POST | `/v1/index/swap` | Blue/green swap | `{from_alias, to_index}` | `{swapped: true}` | 409 |
| GET | `/v1/index/{name}/stats` | Shard/heap/seg stats | — | `IndexStats` | 404 |
| GET | `/metrics` | Prometheus | — | text/plain | — |

### 2.2 Event interface

| Topic / Stream | Direction | Schema | Partition key | Retention |
|---|---|---|---|---|
| `embeddings.ready` | in | `{id, vector[], schema_v}` | id-hash | 7 d |
| `index.swap.audit` | out | `{alias, from, to, ts}` | alias | 30 d |

### 2.3 Backwards-compatibility policy

- Embedding schema version pinned per index; consumers tied to alias not raw index name.
- API additive within major version; `/v2/` for breaking shape changes.
- Filter DSL: subset of OS query DSL — never break parsing.

## 3. Module map

Sketched from the single-file `uber_opensearch_vector_tuning_sim.py`:

```
src/vector_index/
├── index_config.py      # IndexConfig: refresh, flush, merge, source/doc_values, threads
├── cluster_config.py    # ClusterConfig: shards, replicas, K, CSS, mem fit
├── ingest_planner.py    # Spark bulk plan; partition + thread sizing
├── query_router.py      # shard fanout, replica selection, K capping
├── compaction.py        # segment merge policy
├── benchmark.py         # baseline vs tuned; ingest s, I/O amp, sizefac, p99, satQPS
└── observability.py     # metric emission
```

| Module | Responsibility | Stable contract | Notes |
|---|---|---|---|
| `index_config.py` | Knobs that govern ingest | dataclass shape | Versioned |
| `cluster_config.py` | Knobs that govern query | dataclass shape | Versioned |
| `ingest_planner.py` | Spark job submission shape | `plan(corpus, IndexConfig) → job spec` | Side-effect-free planning |
| `query_router.py` | Shard fanout & replica pick | `search(vector, k, filter)` | No business logic |
| `compaction.py` | Segment merge | runs out-of-band | Async; doesn't block ingest |
| `observability.py` | Metric definitions | metric names | Imported everywhere |

Dependency direction: `query_router → cluster_config`; `ingest_planner → index_config → compaction`. No back-edges.

## 4. Key design decisions (ADR-lite)

### ADR-001 — Use FAISS-backed path over Lucene HNSW

- **Context.** Lucene HNSW lacks ANN algorithm flexibility (no IVF-PQ, no GPU), and CPU-bound index build dominates wall-clock at billion scale.
- **Options considered.**
  1. Stay on Lucene HNSW, scale horizontally.
  2. Move to FAISS via OpenSearch k-NN plugin.
  3. Standalone FAISS service outside OS.
- **Decision.** Option 2 — keep OpenSearch as the API + sharding + filtering layer, use FAISS as the engine.
- **Trade-off accepted.** Slightly tighter OS plugin lifecycle, must track plugin/Lucene version compatibility.
- **Reversal cost.** Medium — would require redoing the bulk-ingest path and engine config.

### ADR-002 — Disable `_source` and unused doc_values for the vector field

- **Context.** Storage footprint at 11 TB is dominated by `_source` JSON and doc_values redundancy; vectors don't need either for KNN.
- **Options considered.**
  1. Keep defaults.
  2. Disable `_source` only.
  3. Disable `_source` + doc_values for the vector field.
- **Decision.** Option 3 — store vectors only in the KNN graph; metadata small fields keep their doc_values for filtering.
- **Trade-off accepted.** Cannot reconstruct exact original docs from index; reindex requires the upstream embedding store.
- **Reversal cost.** Low — reindex with defaults.

### ADR-003 — Blue/green reindex with alias swap

- **Context.** Online reindex causes tail regressions during segment churn; can't accept p99 hits at 2k+ QPS.
- **Options considered.**
  1. Online reindex with throttled write.
  2. Blue/green: build new index alongside, swap alias atomically.
  3. Per-shard rolling rebuild.
- **Decision.** Option 2 — clean atomic cutover with rollback.
- **Trade-off accepted.** 2x storage during the rebuild window.
- **Reversal cost.** Low — swap alias back.

## 5. Failure modes & mitigations

| Failure | Detection | Mitigation | Owner |
|---|---|---|---|
| KNN graph evicted from memory | p99 spike + page-fault metric | scale heap, reduce K, more replicas | service |
| CSS saturation on shard ops | cluster_state_publish duration | reduce shard count; batch ops | service |
| Recall drop after embedding refresh | weekly eval | rollback alias to prior color | ML |
| Ingest stuck on slow merge | merge_queue_depth alert | tune merge policy + segment size | service |
| Hot shard from skewed partitioning | per-shard QPS alert | resharding plan; better key | service |

## 6. Open questions

- Do we route different embedding schema versions to different indices and union at query time, or force corpus uniformity?
- GPU path for ingest (FAISS-GPU) — worth it at our refresh cadence?

---
*Last updated: 2026-05-21. Owner: Search Platform / Vector Retrieval.*
