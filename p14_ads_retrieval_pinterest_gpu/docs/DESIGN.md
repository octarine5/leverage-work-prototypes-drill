# p14-ads-retrieval-pinterest-gpu — Design Doc

Companion to `PROPOSAL.md`. Covers the four engineering anchors:
**(1) Service KPIs** · **(2) Interface** · **(3) Modules** · **(4) Key design decisions**.

## 1. Service KPIs (SLOs / SLIs)

| Tier | Metric | Target | Measurement | Error budget | Alert at |
|---|---|---|---|---|---|
| Latency | p50 retrieval | < 12 ms | `http_request_duration_seconds{path="/retrieve",quantile="0.5"}` | — | p50 > 24 ms for 5 min |
| Latency | p99 retrieval | < 50 ms (under bidder budget) | `http_request_duration_seconds{path="/retrieve",quantile="0.99"}` | 0.1% requests | p99 > 50 ms for 10 min |
| Quality | recall@1000 | ≥ 0.92 vs offline brute-force gold | nightly eval job → `retrieval_recall_at_k{k="1000"}` | < 0.90 for any 24 h window | < 0.90 once |
| Throughput | sustained QPS per GPU | ≥ 100k | `rate(http_requests_total{path="/retrieve"}[1m]) / count(gpus)` | — | < 80k QPS / GPU for 10 min |
| Saturation | GPU utilization | ≥ 70% (avoid under-use) and ≤ 90% (avoid queueing) | `DCGM_FI_DEV_GPU_UTIL` | — | < 50% for 15 min OR > 92% for 5 min |
| Availability | success rate | ≥ 99.99% | `1 - rate(http_requests_total{status=~"5.."}[5m]) / rate(http_requests_total[5m])` | ~4.4 min / month | < 99.95% for 5 min |
| Cost | $ / 1M retrievals | < $0.55 | (GPU-hour$ + KV-storage$) / total retrievals | — | > $0.80 for 1 day |
| Freshness | embedding age (p95) | < 15 min | `embedding_age_seconds{quantile="0.95"}` | — | > 30 min |

**SLO derivation.**
- p99 < 50 ms anchors to Pinterest's documented ads bidder budget; below this the bidder can still run a re-ranker and a creative-selection pass.
- recall@1000 ≥ 0.92 is the threshold below which CTR regresses in our offline simulator (the prototype's surplus-K storage is what buys headroom).
- 100k QPS / GPU is the conservative end of the cuVS / RAFT batched-ANN published range for ~128-d fp16 indices.
- 99.99% availability is the chained product of three nines on the GPU path and three nines on the CPU shard fallback (1 − 0.001 × 0.001 ≈ 0.999999, capped at 99.99% because of upstream LB).
- Freshness budget of 15 min comes from the offline-ANN-only path in the Pinterest post; the GPU residual path closes the freshness gap by always serving fresh embeddings.

## 2. Interface

### 2.1 REST API (OpenAPI summary)

| Method | Path | Purpose | Request | Response | Errors |
|---|---|---|---|---|---|
| GET  | `/health`   | Liveness | — | `{"status":"ok"}` | 503 |
| GET  | `/ready`    | Readiness (GPU & KV up?) | — | `{"ready":true,"deps":{"gpu":true,"kv":true,"cpu_fallback":true}}` | 503 |
| GET  | `/metrics`  | Prometheus exposition | — | text/plain | — |
| POST | `/retrieve` | Primary retrieval call | `{"query_key": int?, "query_vec": [float]?, "k": int (≤ 2000), "model_version": str, "freshness_required": bool}` | `{"ad_ids": [int], "neighbor_ids": [int], "path": "kv"|"gpu_ann"|"cpu_fallback", "served_k": int, "latency_breakdown_ms": {...}}` | 400 schema, 404 unknown model_version, 5xx upstream |
| POST | `/batch_retrieve` | Bulk offline mode used by indexer to backfill KV | `{"query_keys":[int], "k":int}` | `{"kv":{"<key>":[int]}}` | 4xx, 5xx |
| GET  | `/index/status` | Report current KV version + embedding-store version | — | `{"kv_version": "...", "embedding_version": "...", "built_at": iso8601}` | 5xx |

Full schema served by FastAPI at `GET /openapi.json` and `GET /docs` (Swagger UI).

Request semantics, derived from `offline_ann_pinterest_ads_prototype.py`:
- If `query_key` is provided and present in the KV blob, the service returns precomputed neighbors sliced to `k` (mirrors `OfflineLookupService.retrieve_ads` — the offline path).
- If `query_key` is absent (KV miss) or `freshness_required=true`, the service computes top-K on the GPU embedding store (mirrors `OnlineANNService.retrieve_ads` + `topk_cosine`, but on-device).
- The ad index `neighbor_id → [ad_ids]` (the `World.ad_index` map in the prototype) is held in a sharded in-process LRU; missing entries return empty `ad_ids` rather than 5xx.

### 2.2 Event interface

| Topic / Stream | Direction | Schema | Partition key | Retention |
|---|---|---|---|---|
| `ads.embeddings.v1` | in | `{ad_id, vec[float16; 128], model_version, ts}` | `ad_id % 1024` | 7 days |
| `ads.kv.refresh.v1` | in | `{kv_version, model_version, blob_uri, built_at}` | `kv_version` | 30 days |
| `ads.retrieval.audit.v1` | out | `{request_id, query_key, path, k, served_k, recall_proxy, latency_ms}` | `request_id` | 14 days |

### 2.3 Backwards-compatibility policy

- Additive only within a major version. `model_version` is a required header — clients may upgrade independently; the service holds two model versions in memory during cutover.
- Deprecation window: 1 release / 90 days.
- Breaking changes go via `/v2/` prefix.

## 3. Module map

Today the prototype is a single file (`offline_ann_pinterest_ads_prototype.py`). The productized service splits it into the following layout. Each module preserves a contract that exists in the prototype to make the lift explicit.

```
src/ads_retrieval_gpu/
├── app.py                 # FastAPI app factory, lifespan wiring
├── routes.py              # HTTP handlers (thin)
├── retrieval.py           # OnlineANNService + OfflineLookupService (from prototype)
├── indexer.py             # OfflineANNIndexer.build_kv (from prototype) — batch job entry point
├── gpu_kernels.py         # topk_cosine, normalize_rows on CUDA (replaces NumPy versions)
├── embedding_store.py     # In-GPU item_embeddings + query_embeddings (replaces `World` dataclass)
├── ad_index.py            # neighbor_id -> [ad_ids] sharded LRU (replaces `World.ad_index` dict)
├── kv_client.py           # Offline KV blob loader + version pinning
├── fallback.py            # CPU HNSW client (degraded path)
├── observability.py       # Metrics + tracing (from monitoring/observability.py)
└── models.py              # Pydantic request / response schemas
```

| Module | Responsibility | Stable contract | Maps to prototype |
|---|---|---|---|
| `routes.py` | HTTP serialization, auth, rate-limit | path → handler | new |
| `retrieval.py` | Orchestrates KV lookup, GPU ANN, fallback | `retrieve_ads(query_key, query_vec, k) -> RetrievalResult` | `OnlineANNService`, `OfflineLookupService` |
| `indexer.py` | Build `<query_key, neighbors>` blob offline | `build_kv(query_keys, k) -> dict` | `OfflineANNIndexer.build_kv` |
| `gpu_kernels.py` | top-K cosine on GPU, embedding L2-norm | `topk_cosine(q, items, k)` | `topk_cosine`, `normalize_rows` |
| `embedding_store.py` | Hold item + query matrices, version pin | `get_items(version)`, `get_query(key, version)` | `World.item_embeddings`, `World.query_embeddings` |
| `ad_index.py` | neighbor_id → ad_ids resolution | `lookup(neighbor_ids) -> [ad_id]` | `World.ad_index` |
| `kv_client.py` | Versioned blob load, swap-on-refresh | `get(key) -> neighbors?` | `OfflineLookupService.kv` |
| `fallback.py` | CPU HNSW shard call | same shape as `retrieval.py` | new |
| `observability.py` | Metric definitions, OTel spans | metric names + labels | new |
| `models.py` | Wire schemas | Pydantic class shape | new |

Dependency direction: `routes → retrieval → {embedding_store, kv_client, ad_index, gpu_kernels, fallback}`. No back-edges.

## 4. Key design decisions (ADR-lite)

### ADR-001 — GPU vs CPU embedding store

- **Context.** The prototype keeps `item_embeddings` as a NumPy matrix in process memory. In production we must hold 200M+ ad embeddings and serve 100k QPS. The dominant cost in the post is the per-request ANN matmul; doing it on CPU caps QPS per shard.
- **Options considered.**
  1. CPU HNSW shards (status quo).
  2. CPU Faiss-IVF (cheap, lossy at scale).
  3. GPU embedding store with batched cosine matmul + on-device top-K (cuVS-style).
- **Decision.** Option 3 — GPU embedding store with fp16 matmul.
- **Trade-off accepted.** Per-GPU memory caps shard size (~50M vectors at 256-d fp16 per A100-80GB), so we still need sharding. GPU $/hr is higher, but $/QPS is ~5× lower.
- **Reversal cost.** Medium. The `embedding_store.py` contract is the same on CPU; reverting means restoring the HNSW shard and disabling the GPU path via feature flag.

### ADR-002 — Approximate (ANN) vs brute-force exact top-K on the residual path

- **Context.** The prototype uses exact `topk_cosine` (`item_mat @ query_vec` then `argpartition`). On 200M ads this is ~50 GFLOPs per query — too expensive even on GPU.
- **Options considered.**
  1. Brute-force exact (prototype behavior, perfect recall, no quality risk).
  2. HNSW on GPU (excellent recall, irregular memory access hurts GPU throughput).
  3. IVF-PQ on GPU (cuVS) with `nprobe` tuned for recall@1000 ≥ 0.92 — coalesced memory access, batched search.
- **Decision.** IVF-PQ on GPU with `nprobe` chosen per shard to hit recall@1000 ≥ 0.92 on the offline eval.
- **Trade-off accepted.** Recall is no longer 1.0; we accept ≥ 0.92 because the post documents the same trade and CTR is stable above 0.90 in our simulator.
- **Reversal cost.** Low — `gpu_kernels.topk_cosine` is the only call site; swapping in brute-force is a flag flip during incident response.

### ADR-003 — Sharding strategy (by ad_id hash vs by embedding cluster)

- **Context.** A single GPU cannot hold the full ad corpus. We must split. The choice affects fan-out per request and KV blob shape.
- **Options considered.**
  1. Random hash sharding on `ad_id` — even GPU load, but every request fans out to every shard.
  2. Cluster-based sharding (k-means on embeddings; each shard owns one cluster) — request routes to top-N clusters only, lower fan-out, but cold clusters under-utilize their GPU.
  3. Hybrid: hash-sharded primary index + cluster-aware *router* that pre-filters to ~3 shards using a coarse centroid lookup.
- **Decision.** Option 3 (hybrid). Coarse centroid lookup runs in <1 ms on CPU; primary fan-out drops from N shards to ~3 with negligible recall loss.
- **Trade-off accepted.** Two-step routing adds operational complexity (centroid refresh job); recall@1000 drops ~0.5 pp at the routing step.
- **Reversal cost.** Medium — would have to rebuild the KV blob and the centroid index. Mitigation: keep Option 1 path live behind a flag.

### ADR-004 — Freshness vs latency trade-off (offline KV vs GPU residual ANN)

- **Context.** The Pinterest post highlights the core limitation: offline ANN cannot serve real-time queries that lack precomputed keys. The prototype shows this explicitly — `OfflineLookupService.retrieve_ads` returns `[]` on KV miss.
- **Options considered.**
  1. Offline-only (post's setup): cheap, fast, but tail / fresh queries silently return empty.
  2. Online-only on GPU: always fresh, but doubles GPU compute vs hybrid.
  3. Hybrid: serve KV lookup when `query_key` hits and `freshness_required=false`; otherwise run GPU residual ANN. Surplus-K stored offline so `k` is tunable online (the post's "fixed-K mitigation").
- **Decision.** Option 3 (hybrid). Head queries (~60–70% of traffic per the prototype's `head_frac`) take the KV path; tail and freshness-required queries take the GPU path.
- **Trade-off accepted.** Two code paths to keep in sync; memory cost of holding both the embedding store and the KV blob.
- **Reversal cost.** Low — feature flag forces all traffic through GPU residual; the KV path becomes a pure read-through cache.

## 5. Failure modes & mitigations

| Failure | Detection | Mitigation | Owner |
|---|---|---|---|
| GPU OOM under traffic burst | `nvidia_smi_memory_used` alert | Admission control via batch-size limiter + spill to CPU fallback | service |
| KV blob corruption / wrong version | `kv_version_mismatch_total` counter | Pin two versions in memory; auto-rollback if mismatch > 0.1% over 1 min | service |
| Embedding model drift after upgrade | nightly recall@1000 eval below 0.90 | Block promotion of new `model_version`; auto-rollback to last-known-good | ML |
| Stale KV (fresh ads not yet indexed) | `embedding_age_seconds{quantile="0.95"}` > 30 min | Force GPU residual path for last 30 min of writes (via `freshness_required=true` from upstream) | service |
| CPU fallback latency blowup during GPU outage | `path="cpu_fallback"` p99 alert | Shed load below known-safe QPS; surface 503 to bidder so it can pick lighter candidates | SRE |
| Hot-shard imbalance | `gpu_util` variance across shards | Centroid refresh job re-balances every 6 h; emergency manual re-shard runbook | platform |

## 6. Open questions

- Is the centroid router worth the operational overhead, or do we ship Option 1 sharding for v1 and add the router in v2 once we have real traffic profiles?
- What's the right cadence for the KV refresh job — 15 min (matches freshness budget) or 5 min (closes the gap further but doubles offline compute)?
- Should the service accept raw text queries and do encoder inference on the same GPU, or keep encoding upstream? The post is silent; the prototype assumes pre-computed vectors.

---
*Last updated: 2026-05-21. Owner: ads retrieval team.*
