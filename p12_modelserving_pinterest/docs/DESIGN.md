# Pinterest-Style GPU Inference Serving — Design Doc

Status: design prototype; productionization scaffolding deferred.
Companion to `PROPOSAL.md`. Covers the four engineering anchors:
**(1) Service KPIs** · **(2) Interface** · **(3) Modules** · **(4) Key design decisions**.

## 1. Service KPIs (SLOs / SLIs)

| Tier | Metric | Target | Measurement | Error budget | Alert at |
|---|---|---|---|---|---|
| Latency | inference p50 (batch=128) | < 10 ms | `inference_seconds{quantile="0.5",batch="128"}` | — | > 25 ms |
| Latency | inference p99 (batch=128) | < 50 ms | `inference_seconds{quantile="0.99"}` | 0.1% | > 100 ms |
| Throughput | sustained QPS / GPU | ≥ 4000 | `rate(requests_total[1m]) / gpus` | — | < 80% |
| Saturation | GPU util | ≥ 70% sustained | `nvidia_gpu_utilization` | — | < 50% / day |
| Copy | H2D p50 | < 1 ms | `h2d_copy_seconds{quantile="0.5"}` | — | > 3 ms |
| Model load | cold load | < 30 s | model load timer | — | > 60 s |
| Cost | $ / 1M inferences | < $0.40 | (gpu$ + cache$) / inferences | — | > $0.80 |
| Availability | success | ≥ 99.9% | `1 - 5xx/total` | 43 min/mo | < 99.5% |

**SLO derivation.** Latency targets anchor to recsys downstream budget (rerank must fit in ~150 ms total). GPU util ≥70% is the consolidation thesis. H2D <1 ms is the explicit baseline-vs-target line from the prototype.

## 2. Interface

### 2.1 Inference API (sketch from `pinterest_gpu_inference_sim.py`)

| Method | Path | Purpose | Request | Response | Errors |
|---|---|---|---|---|---|
| GET | `/health` | Liveness | — | `{"status":"ok"}` | 503 |
| POST | `/v1/infer/{model_id}` | Batched inference | `{batch: [{features...}]}` | `{predictions[]}` | 4xx |
| POST | `/v1/models/{id}/load` | Load model + capture CUDA Graph | `{artifact_uri, static_shape}` | `{state:"ready"}` | 4xx |
| POST | `/v1/models/{id}/unload` | Free GPU memory | — | `{state:"unloaded"}` | 409 |
| GET | `/v1/models/{id}/stats` | GPU util, throughput, cache hit | — | `ModelStats` | 404 |
| GET | `/metrics` | Prometheus | — | text/plain | — |

### 2.2 Event interface (optional)

| Topic / Stream | Direction | Schema | Partition key | Retention |
|---|---|---|---|---|
| `model.deployed` | out | `{model_id, version, gpu_node, ts}` | model_id | 90 d |
| `inference.audit` | out | sampled `{req_id, model_id, latency_ms}` | model_id | 30 d |

### 2.3 Backwards-compatibility policy

- Feature schema versioned per model.
- API additive within major; static-shape requirement is documented per model version.

## 3. Module map

Sketched from `pinterest_gpu_inference_sim.py`:

```
src/serving_gpu/
├── runtime.py            # request orchestrator
├── embedding_pack.py     # consolidate per-feature lookups
├── copy.py               # single H2D buffer pack
├── cuda_graph.py         # capture + replay for static shapes
├── batcher.py            # request batching (size + time window)
├── cache_lib.py          # DRAM + SSD tier for offset cache
├── topology.py           # remove scatter-gather root
└── benchmark.py          # CPU vs naive-GPU vs opt-GPU sweep
```

| Module | Responsibility | Stable contract | Notes |
|---|---|---|---|
| `runtime.py` | Orchestrate end-to-end | request → response | Thin |
| `embedding_pack.py` | Merge per-feature kernels | `pack(features) → packed_tensor` | Static shape |
| `copy.py` | Host→GPU staging | one call per batch | Pinned memory |
| `cuda_graph.py` | Capture & replay | one graph per (model, batch-size) | Fragile across upgrades |
| `batcher.py` | Request batching | size + time window | Tuned per model |
| `cache_lib.py` | DRAM+SSD cache | get/put + TTL | Offsets scatter-gather loss |

Dependency direction: `runtime → batcher → copy → cuda_graph → embedding_pack`; `cache_lib` injected. No back-edges.

## 4. Key design decisions (ADR-lite)

### ADR-001 — Consolidate per-feature embedding ops into one packed kernel

- **Context.** Hundreds of `raw_id→idx→embedding` ops per request meant hundreds of kernel launches; launch overhead dominated small-batch latency.
- **Options considered.**
  1. Keep per-feature kernels (baseline GPU).
  2. Fused kernel that does raw_id→idx→embedding for all features.
  3. Stream-parallel kernels.
- **Decision.** Option 2 — packed kernel.
- **Trade-off accepted.** New feature requires kernel re-pack and graph re-capture.
- **Reversal cost.** Medium — kernel work to revert.

### ADR-002 — Single H2D copy of packed buffer

- **Context.** Hundreds of `cudaMemcpy` calls were the dominant copy cost; scheduling overhead exceeded transfer time at small batch.
- **Options considered.**
  1. Per-feature copy (baseline).
  2. Single packed copy + pinned host memory.
  3. Zero-copy via unified memory.
- **Decision.** Option 2 — pack on host, one copy.
- **Trade-off accepted.** Host-side packing cost; needs pinned memory budget.
- **Reversal cost.** Low.

### ADR-003 — CUDA Graphs require static shapes; we pad

- **Context.** CUDA Graph capture/replay gives big tail-latency wins, but only with static input shapes.
- **Options considered.**
  1. Dynamic shape, no graph (slower).
  2. Pad to fixed shape, capture graph.
  3. Multiple graphs, one per bucket of shape.
- **Decision.** Option 2 + 3 hybrid — pad within bucket; multiple buckets per model.
- **Trade-off accepted.** Wasted compute on small requests in a large bucket.
- **Reversal cost.** Medium.

## 5. Failure modes & mitigations

| Failure | Detection | Mitigation | Owner |
|---|---|---|---|
| CUDA Graph capture fails after driver upgrade | model load failure | pin driver/lib version; rolling canary | platform |
| Cache thrash on hot key | cache_hit drop | size DRAM tier; warm on deploy | service |
| Padding overhead spikes | flops_wasted metric | rebalance buckets | service |
| GPU OOM on big model load | OOMKilled | per-GPU mem cap; reject load | platform |
| Batcher queue saturation | queue_depth alert | scale GPUs; lower batch window | service |

## 6. Open questions

- Multi-model per GPU vs one-per — at what model size does packing make sense?
- CacheLib eviction policy under mixed working sets?

---
*Last updated: 2026-05-21. Owner: Model Serving / GPU Platform.*
