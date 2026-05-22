# TikTok-Style Video LLM Batch on Inferentia2 — Design Doc

Status: design prototype; productionization scaffolding deferred.
Companion to `PROPOSAL.md`. Covers the four engineering anchors:
**(1) Service KPIs** · **(2) Interface** · **(3) Modules** · **(4) Key design decisions**.

## 1. Service KPIs (SLOs / SLIs)

| Tier | Metric | Target | Measurement | Error budget | Alert at |
|---|---|---|---|---|---|
| Latency | per-video inference p50 | < 80 ms | `inference_seconds{quantile="0.5"}` | — | > 150 ms |
| Latency | per-video inference p99 | < 200 ms | `inference_seconds{quantile="0.99"}` | 0.1% | > 400 ms |
| Throughput | batch job throughput | ≥ 5B videos / day | counter / day | — | < 80% target |
| Queue | depth at peak | < 30 min wall-clock | `queue_depth / drain_rate` | — | > 60 min |
| Cost | $ / 1M videos | < $50 | (inf2$) / videos | — | > $80 |
| Saturation | Neuron core util | ≥ 70% sustained | Neuron-monitor | — | < 50% / day |
| Quality | post-quant accuracy drift | < 0.5% pp | weekly eval | 0.5% | > 1% |
| Availability | job success | ≥ 99.9% | `1 - failed/total` | 43 min/mo | < 99.5% |

**SLO derivation.** Latency p99 200 ms is the placeholder from the prototype (and roughly the moderation pipeline budget). Throughput ≥5B/day comes from the moderation team's scan-everything goal. Cost target anchored on the 50% reduction claim.

## 2. Interface

### 2.1 Batch API (sketch from `main.py`)

| Method | Path | Purpose | Request | Response | Errors |
|---|---|---|---|---|---|
| GET | `/health` | Liveness | — | `{"status":"ok"}` | 503 |
| POST | `/v1/jobs` | Submit batch (S3 URI prefix) | `{input_prefix, model_id, bucket: 256|512|1024}` | `{job_id}` | 4xx |
| GET | `/v1/jobs/{id}` | Job status + throughput | — | `{state, processed, qps}` | 404 |
| POST | `/v1/jobs/{id}/cancel` | Cancel | — | `{state:"canceled"}` | 409 |
| GET | `/v1/replicas` | Per-node replica packing report | — | `{node: replicas[]}` | — |
| GET | `/metrics` | Prometheus | — | text/plain | — |

### 2.2 Event interface

| Topic / Stream | Direction | Schema | Partition key | Retention |
|---|---|---|---|---|
| `moderation.requests` | in | `{video_id, model_id, ts}` | video_id | 7 d |
| `moderation.results` | out | `{video_id, scores, model_v, ts}` | video_id | 90 d |

### 2.3 Backwards-compatibility policy

- Model versions pinned per job submit.
- Sequence-length buckets {256, 512, 1024} fixed in v1; new buckets are new bench runs.
- API additive.

## 3. Module map

Sketched from `main.py`:

```
src/video_llm_inf2/
├── model_config.py      # ModelConfig: TP, batch, int8, ngram, replicas
├── neuron_runtime.py    # Neuron compile + load + invoke
├── batcher.py           # static batching, bucket assignment
├── replica_packer.py    # multi-replica per inf2.48xlarge
├── ngram_filter.py      # repeated n-gram filter
├── quantize.py          # FP16/BF16 → INT8
├── autobench.py         # grid search filter on p99<200ms
└── benchmark.py         # baseline (GPU proxy) vs optimized harness
```

| Module | Responsibility | Stable contract | Notes |
|---|---|---|---|
| `model_config.py` | Knob set | dataclass | Versioned |
| `neuron_runtime.py` | Model load/run | `infer(batch) → out` | Backend |
| `batcher.py` | Static batching | bucket assignment | Per model |
| `replica_packer.py` | Replicas per node | `pack(model, node_mem)` | Memory-bound |
| `ngram_filter.py` | Output post-process | `filter(tokens)` | Quality + speed |
| `quantize.py` | INT8 path | `quantize(model)` | Offline step |
| `autobench.py` | Sweep configs | filters p99<target | Used at release |

Dependency direction: `batcher → neuron_runtime → quantize`; `replica_packer` informs deploy. No back-edges.

## 4. Key design decisions (ADR-lite)

### ADR-001 — Inferentia2 + Neuron over GPU for this workload

- **Context.** Cost target of 50% reduction makes GPU infeasible at billion-video scale; Inf2 is purpose-built.
- **Options considered.**
  1. GPU (baseline; too expensive at scale).
  2. Inf2 + Neuron.
  3. Mixed (latency-sensitive on GPU, batch on Inf2).
- **Decision.** Option 2 for the batch path.
- **Trade-off accepted.** Neuron toolchain dependency; one-time port cost.
- **Reversal cost.** Medium — model artifact format differs.

### ADR-002 — Static batching with fixed sequence buckets

- **Context.** Neuron's optimized kernels need static shapes; dynamic batching forfeits the speedup.
- **Options considered.**
  1. Dynamic batching.
  2. Static batching at one fixed length (wastes on short).
  3. Bucketed static batching {256, 512, 1024}.
- **Decision.** Option 3 — three buckets covers >95% of traffic.
- **Trade-off accepted.** Some padding waste in each bucket.
- **Reversal cost.** Low.

### ADR-003 — INT8 quantization with eval gate

- **Context.** INT8 cuts memory ~2x and enables more replicas per node.
- **Options considered.**
  1. Stay FP16/BF16 (less risk, fewer replicas).
  2. INT8 with offline calibration + accuracy gate.
  3. Mixed (INT8 for non-critical layers).
- **Decision.** Option 2 — INT8 with weekly accuracy diff gate (<0.5 pp drift).
- **Trade-off accepted.** Calibration overhead; rollback path needed.
- **Reversal cost.** Low — switch artifact.

## 5. Failure modes & mitigations

| Failure | Detection | Mitigation | Owner |
|---|---|---|---|
| Neuron compile fail on new model | release blocker | pin toolchain; canary on subset | platform |
| Accuracy drift after quantize | eval gate | block release; fall back to FP16 artifact | ML |
| Replica OOM on packing | OOMKilled | per-replica mem budget; reduce N | service |
| Queue backlog spike | queue_depth alert | auto-scale Inf2 fleet | platform |
| Bucket assignment skew | bucket fill imbalance | rebalance bucket boundaries | service |

## 6. Open questions

- 4 vs 8 replicas per `inf2.48xlarge` — at what model size does it tip?
- Speculative decoding viable for this multimodal class?

---
*Last updated: 2026-05-21. Owner: ML Platform / Inferentia.*
