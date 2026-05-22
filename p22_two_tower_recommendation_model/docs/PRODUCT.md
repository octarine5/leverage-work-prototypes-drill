# PRODUCT — p22 Two-Tower Recommendation Model

A multi-service recommendation system: **Two-Tower retrieval** (top-N candidates
from a Faiss ANN index) + **DLRM rerank** (deep cross-feature interaction over
the candidate set) + **Gateway** (single client-facing entry point that
orchestrates the full pipeline, fetches features from a feature store, logs
impressions and clicks, and degrades gracefully when DLRM is down).

## Personas

### 1. RecSys ML Engineer
Owns model quality (recall@K, NDCG, hit rate). Trains the two-tower (cosine
contrastive loss, in-batch negatives) and DLRM rerank models, regenerates
embeddings and the Faiss index, and ships them to serving. Cares about:

- offline eval (recall@10/50/100, NDCG@10) on holdout traffic.
- training pipeline reproducibility (data snapshot, hyperparam log, model
  registry tag).
- safe rollout: shadow → canary → fleet, with a **recall regression gate**
  preventing any deploy whose offline recall@100 drops > 0.5% vs. champion.
- embedding freshness — knows when the index lags real catalog state.

### 2. Application Integrator
The client team (mobile, web, in-app store) consuming the recommendations.
Talks to a single REST endpoint, no model knowledge required. Cares about:

- one stable HTTP contract (`POST /recommend`) — no breaking schema changes.
- predictable p99 latency at the gateway (target < 80 ms).
- request-scoped `request_id` echoed back so they can post a `/click` event
  later for the feedback loop.
- top-K parameter (1..100) and per-user new-user override fields
  (`age_bucket`, `gender`, `country`) for cold-start.

### 3. Ops / SRE
Keeps the system healthy at 99.95% availability. Cares about:

- liveness + dependency health (`/health` aggregates two_tower, dlrm,
  feature_store).
- Prometheus metrics (`/metrics`): request rate, p50/p95/p99, error rate,
  fallback activations, Faiss search latency, Triton inference latency, index
  size, active batch size.
- runbooks for the three failure modes that matter: recall drop, ANN index
  swap gone wrong, embedding staleness / Kafka lag.

## Features

| Feature                       | Owner       | Surface                              |
|-------------------------------|-------------|--------------------------------------|
| Two-Tower retrieval (top-500) | RecSys ML   | `two_tower` service / port 8000      |
| Faiss ANN index (HNSW / IVF)  | RecSys ML   | bundled in two_tower; hot-swap RPC   |
| DLRM rerank (top-K final)     | RecSys ML   | `dlrm` service / port 8001           |
| Gateway orchestration         | Platform    | `gateway` service / port 8080        |
| Feature store (Redis)         | Platform    | `serving.feature_store.FeatureStore` |
| Impression + click logging    | Platform    | Kafka via `serving.feedback`         |
| Embedding refresh job         | RecSys ML   | `scripts/` + batch scheduler         |
| Graceful DLRM fallback        | Platform    | gateway falls back to TT scores      |
| Observability (Prom)          | Ops         | `/metrics` on every service          |

## Non-Goals

- Real-time / streaming model training. Embeddings refresh on a batch cadence.
- Multi-tenant isolation. One model per environment.
- Client-side feature passing for the common path — the gateway resolves
  features server-side. Overrides exist only for cold-start.
