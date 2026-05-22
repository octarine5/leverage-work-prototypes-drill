# Michelangelo-Style Large-Scale ML Platform — Design Doc

Status: design prototype; productionization scaffolding deferred.
Companion to `PROPOSAL.md`. Covers the four engineering anchors:
**(1) Service KPIs** · **(2) Interface** · **(3) Modules** · **(4) Key design decisions**.

## 1. Service KPIs (SLOs / SLIs)

| Tier | Metric | Target | Measurement | Error budget | Alert at |
|---|---|---|---|---|---|
| Latency | inference p50 | < 5 ms | `inference_seconds{quantile="0.5"}` | — | > 15 ms |
| Latency | inference p99 | < 30 ms | `inference_seconds{quantile="0.99"}` | 0.1% | > 60 ms |
| Throughput | sustained QPS / box | ≥ 800 | `rate(requests_total[1m]) / replicas` | — | < 80% |
| Training | launch latency | < 60 s | job submit → first epoch | — | > 180 s |
| Multi-tenant | GPU util | ≥ 70% sustained | `nvidia_gpu_utilization` | — | < 50% / day |
| Quality | train/serve parity violations | < 1/mo | offline-online feature diff | — | > 3/mo |
| Cost | $ / 1M inferences | < $0.50 | (serving$ + KV$) / inferences | — | > $1 / day |

**SLO derivation.** p99<30ms is the budget downstream ranking/A-B stacks need. Train/serve parity is monitored by feature-by-feature diffing on sampled requests. GPU util target reflects the multi-tenant consolidation thesis.

## 2. Interface

### 2.1 Serving API (sketch from `michelangelo_toy.py`)

| Method | Path | Purpose | Request | Response | Errors |
|---|---|---|---|---|---|
| GET | `/health` | Liveness | — | `{"status":"ok"}` | 503 |
| POST | `/v1/predict/{model_uuid}` | Inference by UUID | `{entity_id, features?}` | `{prediction, model_uuid, tag}` | 4xx |
| POST | `/v1/predict/by-tag/{tag}` | Inference by tag (routes to UUID) | `{entity_id}` | same | 404 |
| POST | `/v1/models` | Register model | `{uuid, artifact_uri, dsl, tag?}` | `{uuid}` | 4xx |
| POST | `/v1/models/{uuid}/tag` | Move a tag (canary/promote) | `{tag}` | `{ok}` | 409 |
| GET | `/v1/features/{key}` | Direct feature fetch (admin) | — | `{value, ts}` | 404 |
| GET | `/metrics` | Prometheus | — | text/plain | — |

### 2.2 Event interface

| Topic / Stream | Direction | Schema | Partition key | Retention |
|---|---|---|---|---|
| `features.updates` | in | `{entity_id, feature, value, ts}` | entity_id | 7 d |
| `model.deployments` | out | `{uuid, tag, ts}` | model_family | 90 d |
| `inference.audit` | out | sampled `{entity_id, features_used, prediction}` | model_uuid | 30 d |

### 2.3 Backwards-compatibility policy

- DSL grammar additive within major; deprecated ops keep working 1 release.
- Model artifact format pinned to a serving-runtime version.
- API additive; new fields optional.

## 3. Module map

Sketched from `michelangelo_toy.py`:

```
src/ml_platform/
├── feature_store.py    # KV simulated as Cassandra
├── dsl/
│   ├── compiler.py     # parse + compile DSL expressions
│   └── runtime.py      # apply compiled expressions in train + serve
├── model_repo.py       # UUID + tag registry
├── serving_container.py # multi-model host, UUID/tag routing
├── pipelines/
│   ├── batch_precompute.py  # 7d windows
│   └── streaming_update.py  # 1h windows
└── benchmark.py        # baseline-scan vs store-fetch
```

| Module | Responsibility | Stable contract | Notes |
|---|---|---|---|
| `feature_store.py` | KV reads/writes | `get(entity_id, feature)` | Hot-key safe |
| `dsl/compiler.py` | DSL → IR | `compile(expr_list)` | Same IR in train + serve |
| `model_repo.py` | UUID + tag registry | registry schema | Versioned |
| `serving_container.py` | Multi-model host | UUID-keyed routing | Stateless wrt model state |
| `pipelines/*` | Feature backfill + stream | writes to `feature_store` | Out-of-band |

Dependency direction: `serving_container → model_repo + feature_store + dsl/runtime`. Pipelines write to feature_store one-way.

## 4. Key design decisions (ADR-lite)

### ADR-001 — Feature Store fetch at serving time, not per-request scan

- **Context.** Baseline scans raw events per request; that's an order of magnitude latency penalty and pinned us at ~80 ms p99.
- **Options considered.**
  1. Per-request raw scan (baseline).
  2. Pre-computed features in KV; serving reads.
  3. Hybrid: cached projection + raw scan for cold features.
- **Decision.** Option 2 — pre-computed features in KV; serving never scans.
- **Trade-off accepted.** Feature freshness depends on pipeline lag; cold features unavailable.
- **Reversal cost.** High — fundamental architecture.

### ADR-002 — Shared DSL compiled once for training and serving

- **Context.** Train/serve drift comes from feature logic divergence; we need structural prevention, not testing.
- **Options considered.**
  1. Hand-mirrored Python/SQL in both paths.
  2. Shared DSL compiled to a single IR, applied in both contexts.
  3. Code-gen Python from a notebook artifact.
- **Decision.** Option 2 — DSL compile-once, eval-twice.
- **Trade-off accepted.** DSL expressiveness ceiling; some features need UDFs.
- **Reversal cost.** High — touches every model.

### ADR-003 — Multi-model serving container with UUID + tag routing

- **Context.** Per-model containers waste GPU/CPU; safe rollouts need atomic tag flips.
- **Options considered.**
  1. One container per model.
  2. Multi-model container, UUID-routed only.
  3. Multi-model + mutable tag aliases (chosen).
- **Decision.** Option 3 — UUID is permanent; tag (e.g., `prod`, `canary`) routes percentage of traffic.
- **Trade-off accepted.** Container memory grows with model count; noisy-neighbor risk.
- **Reversal cost.** Low — fall back to UUID-only.

## 5. Failure modes & mitigations

| Failure | Detection | Mitigation | Owner |
|---|---|---|---|
| Feature Store hot key | per-key latency alert | request coalesce + local cache | service |
| Stale features (pipeline lag) | freshness alert | block deploys; fall back to last-known | data |
| Bad tag flip | error-rate spike | auto-rollback tag | service |
| Model OOM in shared container | OOMKilled metric | per-model memory cap; quarantine | service |
| DSL incompatibility on upgrade | compile test fails | block release | platform |

## 6. Open questions

- Do we support per-model feature schemas or unify across the org?
- Streaming vs batch precedence when both write the same key?

---
*Last updated: 2026-05-21. Owner: ML Platform.*
