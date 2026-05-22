# p22-two-tower-recsys — Design Doc

Companion to `PROPOSAL.md`. Covers the four engineering anchors:
**(1) Service KPIs** · **(2) Interface** · **(3) Modules** · **(4) Key design decisions**.

## 1. Service KPIs (SLOs / SLIs)

| Tier | Metric | Target | Measurement | Error budget | Alert at |
|---|---|---|---|---|---|
| Latency | retrieve p50 | < 12 ms | `http_request_duration_seconds{path="/recommend",service="two-tower",quantile="0.5"}` | — | p50 > 24 ms for 5 min |
| Latency | retrieve p99 | < 30 ms | `http_request_duration_seconds{path="/recommend",service="two-tower",quantile="0.99"}` | 0.1% requests | p99 > 30 ms for 10 min |
| Latency | end-to-end p99 (gateway) | < 80 ms | `http_request_duration_seconds{path="/recommend",service="gateway",quantile="0.99"}` | 0.1% | p99 > 80 ms for 10 min |
| Quality | recall@1000 vs full scoring | ≥ 0.90 | offline eval nightly + shadow scoring 1% live traffic | — | < 0.85 daily |
| Throughput | sustained QPS | ≥ 10 000 | `sum(rate(http_requests_total{service="gateway"}[1m]))` | — | < 8k for 10 min |
| Availability | success rate | ≥ 99.95% | `1 - rate(http_requests_total{status=~"5.."}[5m]) / rate(http_requests_total[5m])` | 21.6 min/month | < 99.9% for 5 min |
| Cost | $ / 1M recommendations | < $2.50 | (Triton GPU$ + serving$ + Redis$ + Kafka$) / total requests | — | > $3.75 for 1 day |
| Saturation | Triton GPU util | < 80% sustained | `nv_gpu_utilization` via Triton metrics | — | > 90% for 10 min |
| Freshness | embedding refresh lag | < 60 s | `embedding_refresh_lag_seconds` (custom: now − last_index_swap_ts) | — | > 120 s |
| Cache | embedding cache hit rate | ≥ 0.60 | `rate(cache_hits_total[5m]) / (rate(cache_hits_total[5m]) + rate(cache_misses_total[5m]))` | — | < 0.40 for 30 min |

**SLO derivation.** The 30 ms retrieval p99 is set by the 100 ms end-to-end perceptible-latency budget for feed-style surfaces (Akamai 2017 + internal user studies), minus 50 ms for rerank/feature fetch and 20 ms for client RTT. recall@1000 ≥ 0.9 is the published threshold above which the downstream DLRM ranker is no longer recall-bound (internal A/B). 60 s freshness is set by the click-loop SLA — recommendations must reflect interactions from "this session, a minute ago" or users notice staleness.

## 2. Interface

### 2.1 REST API (OpenAPI summary)

The system exposes three FastAPI services. Clients hit the **gateway**; the two-tower and DLRM APIs are internal.

#### Gateway (`gateway.api:app`, port 8080) — client entry point

| Method | Path | Purpose | Request | Response | Errors |
|---|---|---|---|---|---|
| GET  | `/health`     | Aggregate liveness (two-tower + DLRM + feature store) | — | `{"status":"ok"\|"degraded","two_tower":bool,"dlrm":bool,"feature_store":bool}` | — |
| GET  | `/metrics`    | Prometheus exposition | — | text/plain | — |
| POST | `/recommend`  | Full pipeline: retrieve top-K candidates and rerank | `{user_id:int, top_k:int=10, age_bucket?:int, gender?:int, country?:int}` | `{request_id, user_id, item_ids:[int], scores:[float], retrieval_k, cache_hit, latency_ms}` | 404 no candidates, 503 retrieval down |
| POST | `/click`      | Log click event for feedback loop | `{request_id, user_id, item_id}` | `{"status":"ok"}` | — |

#### Two-tower retrieval (`two_tower.serve.api:app`, port 8000) — internal

| Method | Path | Purpose | Request | Response | Errors |
|---|---|---|---|---|---|
| GET  | `/health`     | Liveness + Triton + Faiss index ready | — | `{"status":"ok","triton":bool,"index_size":int}` | 503 |
| GET  | `/metrics`    | Prometheus exposition | — | text/plain | — |
| POST | `/recommend`  | User-tower inference + Faiss ANN search | `{user_id, age_bucket, gender, country, top_k=500}` | `{item_ids:[int], scores:[float], cache_hit:bool, latency_ms:float}` | 503 Triton down (fallback served) |

#### DLRM rerank (`dlrm.serve.api:app`, port 8001) — internal

| Method | Path | Purpose | Request | Response | Errors |
|---|---|---|---|---|---|
| GET  | `/health`     | Liveness | — | `{"status":"ok"}` | 503 |
| GET  | `/metrics`    | Prometheus exposition | — | text/plain | — |
| POST | `/rank`       | Score user × items, return top-K | `{user:{...}, items:[{item_id,category,brand_id,price_bucket},...], top_k}` | `{item_ids:[int], scores:[float], latency_ms:float}` | 503 Triton down |

Full schema: served by FastAPI at `GET /openapi.json` and `GET /docs` (Swagger UI) on each port.

### 2.2 Event interface

| Topic / Stream | Direction | Schema | Partition key | Retention |
|---|---|---|---|---|
| `recommendation_events` (Kafka) | out | `{event:"impression"\|"click", request_id, user_id, item_ids?, item_id?, scores?, latency_ms?, ts}` | `user_id` | 7 days |
| `embedding_refresh_jobs` (internal) | in | `{tower:"user"\|"item", model_version, artifact_uri, ts}` | `tower` | — |

### 2.3 Backwards-compatibility policy

- Additive only within a major version (new optional fields OK; no field removals).
- Deprecation window: 1 release / 90 days.
- Breaking changes go via `/v2/` prefix.
- Two-tower embedding dimensionality is part of the contract — bumping it requires coordinated rerank-model + index rebuild and a `/v2/` rollout.

## 3. Module map

```
p22_two_tower_recommendation_model/
├── gateway/
│   ├── api.py             # FastAPI orchestrator (port 8080) — public entry point
│   └── __init__.py
├── two_tower/
│   ├── model.py           # User + item tower nn.Module definitions
│   ├── train.py           # Offline training: contrastive loss, hard-negative mining
│   ├── build_index.py     # Build Faiss IVF-PQ from trained item tower
│   └── serve/
│       └── api.py         # FastAPI retrieval service (port 8000)
├── dlrm/
│   ├── model.py           # DLRM ranker (interactions over user × item features)
│   ├── train.py           # Offline training: binary cross-entropy on clicks
│   └── serve/
│       └── api.py         # FastAPI rerank service (port 8001)
├── serving/
│   ├── cache.py           # EmbeddingCache (Redis, 5 min TTL, jittered)
│   ├── feature_store.py   # FeatureStore (Redis): get_user, get_item, ping
│   ├── feedback.py        # FeedbackProducer (Kafka impression + click logging)
│   ├── fallback.py        # FallbackRanker (Faiss-only when Triton is down)
│   ├── index_manager.py   # IndexManager (hot-swap Faiss index, poll every 60s)
│   ├── batch_scheduler.py # Dynamic batching wrapper around Triton client
│   └── metrics.py         # Prometheus counters/histograms shared across services
├── data/
│   ├── generate_data.py   # Synthetic train data generator
│   └── preprocess.py      # Feature encoding pipeline
├── eval/
│   └── evaluate.py        # recall@K, NDCG@K, AUC computation
├── scripts/
│   └── seed_redis.py      # Bootstrap feature store with sample features
├── triton_models/         # ONNX exports + Triton config.pbtxt
├── artifacts/             # Trained .pt, .onnx, .faiss outputs
└── monitoring/observability.py  # Drop-in metrics + tracing
```

| Module | Responsibility | Stable contract | Notes |
|---|---|---|---|
| `gateway/api.py` | Orchestrate retrieve → fetch features → rerank → log; degrade gracefully | HTTP routes above | Thin; no business logic beyond pipeline wiring |
| `two_tower/serve/api.py` | User-tower inference + Faiss ANN search + cache | `/recommend` schema | Stateless except for in-memory Faiss index (hot-swappable) |
| `dlrm/serve/api.py` | Reranking GPU inference | `/rank` schema | Batched via Triton dynamic batching |
| `serving/cache.py` | Embedding cache | `get(key)/set(key, vec, ttl)` | Redis-backed; jittered TTL to avoid stampede |
| `serving/index_manager.py` | Faiss index hot-swap | `search(qv, k) → (ids, scores)`; `refresh()` | Double-buffered; poll `INDEX_POLL_S` (default 60s) |
| `serving/feedback.py` | Kafka impression/click producer | `log_impression`, `log_click` | Falls back to local file on Kafka outage (warning-level) |
| `serving/fallback.py` | Faiss-only ranker when Triton is down | `recommend(user_features, k)` | Uses last cached user embedding |
| `serving/metrics.py` | Prometheus registry | metric names + label set | Single source of truth; imported by every service |
| `monitoring/observability.py` | OTel + Prom middleware | `install_observability(app, name)` | Idempotent; optional `/health`, `/ready`, `/metrics` |

Dependency direction: `gateway → (two_tower, dlrm) → serving → infra (Redis, Kafka, Triton)`. No back-edges.

## 4. Key design decisions (ADR-lite)

### ADR-001 — Two-tower architecture for candidate retrieval

- **Context.** We need to score 1–10M items per request with a recall@1000 ≥ 0.9 SLO and a p99 < 30 ms latency budget. Full-pass scoring with a heavy ranker is ~3 orders of magnitude too slow; pure lexical (BM25) misses semantic matches and benchmarks at ~0.78 recall on internal data.
- **Options considered.**
  1. **Single-stage GBM ranker** over full corpus — only feasible up to ~10k items; cannot scale to our 10M item catalogue.
  2. **BM25 / Elasticsearch retrieval + GBM rerank** — current baseline; recall@1000 ≈ 0.78, p99 ≈ 180 ms, no semantic embeddings.
  3. **Two-tower (user tower + item tower → dot product over Faiss ANN) + DLRM rerank** — separates representation from interaction modeling; item embeddings precomputed offline so online cost is one user-tower forward pass + an ANN search.
  4. **Cross-encoder retrieval (e.g. BERT-bi-encoder with attention)** — best recall but ~50× compute; latency-prohibitive for the candidate phase.
- **Decision.** Option 3. Two-tower with shared embedding-dimension ≈ 128. User tower runs online; item tower runs offline → Faiss IVF-PQ index. DLRM handles the heavy user × item interactions only on the ~500-item shortlist.
- **Trade-off accepted.** Two-tower cannot express user × item interactions directly; we offload that to DLRM rerank. We also pay an embedding refresh cost (~60s lag).
- **Reversal cost.** Medium. Swapping to a different retriever (HNSW, cross-encoder distilled) requires re-exporting models to Triton and rebuilding indices, but the gateway contract (`/recommend`) stays unchanged.

### ADR-002 — Periodic embedding refresh (60s poll) vs streaming online updates

- **Context.** User and item embeddings drift as user behavior and catalog change. The recommender must reflect a click within ~60s to satisfy the freshness KPI without overloading the index-rebuild path.
- **Options considered.**
  1. **Daily batch refresh** — simplest; 24h lag; loses session-level relevance (current baseline behavior).
  2. **Periodic poll-and-swap (60s)** — IndexManager polls artifact store every `INDEX_POLL_S` (default 60s); incremental rebuilder writes new index in background; manager hot-swaps with double-buffering when checksum changes.
  3. **Streaming per-event index update** — Faiss does not natively support concurrent writes; would require a custom index or HNSW with locks → much more code surface and a new failure mode.
- **Decision.** Option 2. Index rebuilder runs offline (separate job), writes versioned artifacts; serving nodes poll and swap. User embeddings are recomputed per-request through the user tower (no staleness there); only item index has the 60s refresh lag.
- **Trade-off accepted.** Up to 60s lag on new-item availability — acceptable per product. Memory cost during swap is ~2× one index footprint.
- **Reversal cost.** Low. Polling interval is a config; switching to streaming would be a larger lift but stays behind `IndexManager.search()`.

### ADR-003 — Faiss IVF-PQ ANN index choice over HNSW / Annoy / ScaNN

- **Context.** We need top-500 retrieval over 1–10M 128-dim vectors in < 5 ms with bounded memory, refreshable on a 60s cadence, and operable on commodity CPU (Triton GPUs reserved for tower inference).
- **Options considered.**
  1. **Brute-force (flat) Faiss** — exact recall; ~30 ms search on 1M vectors single-threaded; fine for small corpora but won't hold 10M at <5 ms.
  2. **HNSW (graph index)** — best recall/latency Pareto point but slow to build (~30 min on 10M), high RAM (~1.5–2× of vectors), and rebuild is single-shot (no incremental).
  3. **Faiss IVF-PQ (inverted file + product quantization)** — sub-linear search via coarse quantizer; PQ compresses to 16–32 B per vector; builds in minutes; recall ≈ 0.92 at `nprobe=16`, `m=16`, `nbits=8` on our benchmark.
  4. **Annoy / ScaNN** — Annoy is older and slower; ScaNN matches Faiss-IVF-PQ but ties us to a single vendor's release cadence.
- **Decision.** Faiss IVF-PQ with `nlist=4096`, `m=16`, `nbits=8`, `nprobe=16` (tunable per corpus). Faiss is the lingua franca, supports GPU build path if needed, and the `IndexManager` already wraps it.
- **Trade-off accepted.** Recall drops from 1.0 (flat) to ~0.92 — within our ≥ 0.90 SLO. PQ-quantization adds a small re-ranking step we already cover with DLRM.
- **Reversal cost.** Low. `IndexManager` exposes a `search(qv, k)` contract; swapping to HNSW or a managed vector DB (Pinecone, Weaviate) is a single-file change.

## 5. Failure modes & mitigations

| Failure | Detection | Mitigation | Owner |
|---|---|---|---|
| Triton GPU saturation / OOM | `nv_gpu_utilization` > 90% sustained + `triton_latency` p99 alert | Circuit breaker → cached-embedding path via `FallbackRanker`; horizontal scale-out trigger | serving |
| Redis cache stampede on TTL expiry | `cache_misses_total` spike + tail-latency alert | Jittered TTL on cache entries; request coalescing inside `EmbeddingCache.get()` | serving |
| Faiss index hot-swap RAM spike | container OOM-kill / restart-count alert | Memory request sized for 2× index; staggered swap across replicas | platform |
| DLRM service down | `/health` reports `dlrm:false` | Gateway returns two-tower scores (already wired); user-visible only as slightly noisier ranking | serving |
| Kafka broker unavailable | `feedback_producer_errors_total` rising | Local file fallback in `FeedbackProducer`; replay job drains on recovery | platform |
| Embedding drift (recall regression) | nightly recall@1000 < 0.85 | Auto-rollback to last-known-good Faiss index version; page ML owner | ML |
| Stale item index (>120s lag) | `embedding_refresh_lag_seconds` alert | Trigger index-builder re-run; degrade gracefully to previous index | platform |
| nginx LB single-replica | LB health alert | Promote to 2+ replicas behind ALB in prod (k8s manifest already provides HPA on app pods) | platform |

## 6. Open questions

- Should we expose embedding-dimension and Faiss params as per-tenant config to support model A/B without a redeploy?
- What's the right memory budget for the embedding cache as catalog grows past 10M items — switch to LRU with size cap instead of TTL-only?
- Should `/recommend` accept an optional `experiment_id` to support shadow scoring against an alternate model version inside the same request?

---
*Last updated: 2026-05-21. Owner: Recommendation Platform.*
