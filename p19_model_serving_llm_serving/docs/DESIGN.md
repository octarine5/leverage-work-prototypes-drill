# p19-llm-serving — Design Doc

Companion to `PROPOSAL.md`. Covers the four engineering anchors:
**(1) Service KPIs** · **(2) Interface** · **(3) Modules** · **(4) Key design decisions**.

## 1. Service KPIs (SLOs / SLIs)

| Tier | Metric | Target | Measurement | Error budget | Alert at |
|---|---|---|---|---|---|
| Latency | TTFT p50 (first token) | < 150 ms | `histogram_quantile(0.5, sum(rate(llm_ttft_seconds_bucket[5m])) by (le))` | — | p50 > 2× target for 5 min |
| Latency | TTFT p99 (first token) | < 500 ms | `histogram_quantile(0.99, sum(rate(llm_ttft_seconds_bucket[5m])) by (le))` | 0.05% requests | p99 > target for 10 min |
| Latency | Per-token p99 (steady) | < 50 ms | `histogram_quantile(0.99, sum(rate(llm_intertoken_seconds_bucket[5m])) by (le))` | 0.1% tokens | p99 > 75 ms for 10 min |
| Throughput | Tokens/sec/GPU sustained | ≥ 1000 | `sum(rate(llm_tokens_generated_total[1m])) / count(gpu_info)` | — | < 800 for 10 min |
| Throughput | Concurrent sequences | ≥ 48 / GPU | `avg(llm_active_sequences)` | — | < 24 for 10 min |
| Availability | Request success rate | ≥ 99.95% | `1 - rate(llm_requests_total{status=~"5.."}[5m]) / rate(llm_requests_total[5m])` | 22 min/month | < 99.9% for 5 min |
| Cost | $ / 1M output tokens | < $1.20 | `gpu_hour_cost_total / (llm_tokens_generated_total / 1e6)` | — | > $1.50 for 1 day |
| Saturation | GPU utilization | ≥ 70% sustained, < 92% peak | `avg(nvidia_smi_utilization_gpu_ratio)` | — | < 50% for 30 min OR > 92% for 10 min |
| Saturation | KV cache occupancy | < 85% | `kv_cache_blocks_used / kv_cache_blocks_total` | — | > 90% for 5 min (eviction risk) |
| Freshness | Model swap drain time | < 60 s | `llm_model_swap_drain_seconds` | — | > 180 s |

**SLO derivation.**
- TTFT < 500 ms p99 is the perceptual threshold for "instant" in chat UX research; below this users do not retry.
- Per-token < 50 ms p99 → 20 tokens/sec/user, which exceeds human reading rate (~5 tokens/sec) by 4× and prevents stream stalls.
- 1000 tokens/sec/GPU is the 3× lift over our 320 baseline (see PROPOSAL §3) at iso-latency.
- 99.95% availability matches the SLA we commit upstream to product surfaces; gives 22 min/mo error budget for rolling deploys + model swaps.
- GPU util floor of 70% is the threshold above which our $/token target ($1.08) is feasible at H100 list pricing.

## 2. Interface

### 2.1 REST API (OpenAPI summary)

OpenAI-compatible surface so existing SDK clients work with a base-URL flip.

| Method | Path | Purpose | Request | Response | Errors |
|---|---|---|---|---|---|
| GET  | `/health`  | Liveness | — | `{"status":"ok"}` | 503 |
| GET  | `/ready`   | Readiness (model loaded?) | — | `{"ready":true,"deps":{"model":"loaded","kv_cache":"ok"}}` | 503 |
| GET  | `/metrics` | Prometheus exposition | — | text/plain | — |
| GET  | `/v1/models` | List served models | — | `{"data":[{"id":"...","ready":true}]}` | 5xx |
| POST | `/v1/chat/completions` | Chat completion (sync or stream) | OpenAI ChatCompletionRequest | OpenAI ChatCompletionResponse or SSE stream of deltas | 400 validation, 429 over-budget, 503 model swap |
| POST | `/v1/completions` | Raw text completion | OpenAI CompletionRequest | OpenAI CompletionResponse | same |
| POST | `/v1/embeddings` | Embedding (separate fleet, same surface) | `{"model":"...","input":["..."]}` | `{"data":[{"embedding":[...]}]}` | 400, 5xx |
| POST | `/admin/models/{id}/load` | Hot-load a model variant | `{"weights_uri":"s3://..."}` | `{"status":"loading","etag":"..."}` | 4xx, 5xx |
| POST | `/admin/models/{id}/swap` | Atomic swap to loaded variant | `{"to_etag":"..."}` | `{"swapped":true,"drain_ms":...}` | 409 conflict, 5xx |

Full schema: served by FastAPI at `GET /openapi.json` and `GET /docs` (Swagger UI).

### 2.2 Event interface

| Topic / Stream | Direction | Schema | Partition key | Retention |
|---|---|---|---|---|
| `llm.requests.audit` | out (Kafka) | `{request_id, tenant_id, model, prompt_tokens, completion_tokens, ttft_ms, total_ms, cost_usd}` | `tenant_id` | 30 days |
| `llm.kv_cache.events` | out | `{event:"evict\|admit",seq_id,blocks,reason}` | `gpu_id` | 7 days |
| `llm.model.lifecycle` | out | `{event:"load\|swap\|unload",model_id,etag,duration_ms}` | `model_id` | 90 days |

### 2.3 Backwards-compatibility policy

- OpenAI surface frozen at the version we shipped — additive only (new optional fields OK).
- Admin API versioned via `/admin/v1/...`; breaking changes go to `/admin/v2/`.
- Deprecation window: 1 release / 90 days, dual-write for 30 days on event streams.

## 3. Module map

```
src/llm_serving/
├── app.py             # FastAPI app factory, wiring, lifespan (model load on startup)
├── routes.py          # OpenAI-compatible HTTP handlers (thin)
├── admin_routes.py    # /admin/models/* — load, swap, unload
├── scheduler.py       # Continuous batching scheduler — admit, step, evict
├── kv_cache.py        # Paged KV cache allocator + reference counting
├── speculative.py     # Draft-and-verify decoding loop
├── model_registry.py  # Model variants, ETags, atomic swap state machine
├── engine.py          # Inference engine wrapper (vLLM/TRT-LLM adapter)
├── tokenizer_pool.py  # Per-model tokenizer cache (avoid reload cost)
├── observability.py   # Metrics + tracing instrumentation (from monitoring/)
└── models.py          # Pydantic request / response schemas
```

| Module | Responsibility | Stable contract | Notes |
|---|---|---|---|
| `routes.py` | HTTP serialization, auth, rate-limit, SSE streaming | OpenAI v1 paths | No business logic; calls `scheduler.submit(...)` |
| `scheduler.py` | Continuous batching admission + iteration step | `submit(seq) -> stream`, `step() -> tokens` | Owns the hot loop; ~1 ms per step at 48-concurrent |
| `kv_cache.py` | Paged block allocator, copy-on-write for prefix sharing | `allocate(seq, n_blocks)`, `free(seq)`, `share_prefix(src, dst)` | Failure mode: OOM → caller drains lowest-priority seq |
| `speculative.py` | Draft model + verify pipeline | `propose(prompt) -> draft_tokens`, `verify(draft) -> accepted` | Bypassable per-request (`spec=false` header for debugging) |
| `model_registry.py` | Track {model_id, etag, state} | `load(uri)`, `swap(id, etag)`, `current(id)` | State machine: LOADING → READY → ACTIVE → DRAINING → RETIRED |
| `engine.py` | Forward pass adapter | `forward(batch) -> logits` | Pluggable: vLLM backend in v1, TRT-LLM in v2 |
| `observability.py` | Metric definitions, OTel spans | metric names + labels | Imported by `routes`, `scheduler`, `kv_cache` |
| `models.py` | Wire schemas | Pydantic class shape | Mirrors OpenAI spec; pinned per OpenAI SDK version |

Dependency direction: `routes → scheduler → {kv_cache, speculative, engine, model_registry}`. No back-edges. `observability` is a leaf import.

## 4. Key design decisions (ADR-lite)

### ADR-001 — Continuous batching over static batching

- **Context.** Static batching gates throughput on the slowest decode in the batch — GPU sits idle for short sequences while the longest one finishes. With prompt-length variance of 10–2000 tokens in our traces, padding waste runs 50–70%.
- **Options considered.**
  1. **Static batching with timeout.** Simple, well-understood. Caps throughput at ~320 tok/s/GPU on our 70B target.
  2. **Continuous batching (iteration-level scheduling).** Admit/evict per forward step. Used by vLLM, Orca, TGI v2. ~3× throughput in published benchmarks.
  3. **Speculative pipelining.** Different problem axis — orthogonal, can layer on top of either.
- **Decision.** Continuous batching, iteration-level admission. Scheduler runs every forward step (~10–25 ms), admits new sequences when KV cache + compute headroom allows, evicts on starvation.
- **Trade-off accepted.** Scheduler becomes the critical hot path; bugs here surface as throughput collapse. Higher engineering complexity than option (1).
- **Reversal cost.** Medium. Engine adapter layer abstracts this; fallback to option (1) requires a config flip and ~1 week of perf tuning. Would force a reversal if scheduler tail latency stalls exceed 100 ms p99 in production.

### ADR-002 — Paged KV cache with 16-token blocks

- **Context.** KV cache is the dominant GPU memory consumer for 70B inference at scale (~120 GB at full batch). Contiguous allocation fragments badly when sequences finish out-of-order, capping concurrent sequences at ~12.
- **Options considered.**
  1. **Contiguous per-sequence cache.** Simplest. Caps concurrency, can't share prefixes.
  2. **Paged KV cache, fixed block size (vLLM-style).** Logical→physical block table per sequence. Cheap copy-on-write for prefix sharing. Block size 16 tokens balances allocator overhead vs. fragmentation.
  3. **Per-token paging.** Maximum density, but block table lookups dominate at 1 entry per token.
- **Decision.** Paged KV with 16-token blocks. Block table indirection per sequence; reference-counted blocks enable prefix sharing across sequences for system prompts and RAG context (we observe 35% prefix-share opportunity in agent traffic).
- **Trade-off accepted.** ~3% kernel-level overhead vs. contiguous (gather/scatter on block table). Worth it for 4× concurrency uplift.
- **Reversal cost.** High. KV layout is wired into the attention kernel; reverting means re-validating kernels across model families. Only force a reversal if a fundamentally different attention algorithm (e.g., Mamba/SSM) replaces the workload.

### ADR-003 — Speculative decoding with 1B draft model + 2.5× expected acceptance

- **Context.** Decode is memory-bandwidth bound; the matmuls under-utilize compute. If we can verify multiple tokens per forward pass, we amortize memory traffic across more output tokens.
- **Options considered.**
  1. **No speculation.** Baseline; matches vLLM default.
  2. **Draft model (small LM proposes k tokens, target verifies in one pass).** Acceptance rate workload-dependent — 1.8–3× in published results.
  3. **Medusa-style multi-head speculation.** No separate draft model, but requires fine-tuning the target.
- **Decision.** Draft model approach (option 2). Use a 1B-param same-family draft for each 70B target. Lookahead k=5 tokens per round. Track acceptance rate per request type; bypass speculation when acceptance < 1.3× (structured-output traffic).
- **Trade-off accepted.** Extra GPU memory for the draft (~2 GB at INT8). Wasted compute when rejection rate is high. Mitigated by adaptive bypass.
- **Reversal cost.** Low. Speculation is opt-in via request flag; killing it is a config change. Would reverse if average acceptance falls below 1.5× across the fleet (then it costs more than it saves).

### ADR-004 — Atomic model swap via dual-buffer load and traffic drain

- **Context.** Reloading model weights on a serving GPU is a 30–60s blackout. We need to swap variants (fine-tune updates, quantization changes, hotfixes) without dropping the 99.95% SLO.
- **Options considered.**
  1. **Rolling deploy (kill pod, new pod with new weights).** 60s+ per pod; depends on autoscaler; loses warm KV cache.
  2. **Dual-buffer load (new weights into spare GPU memory, atomic pointer flip, drain old).** Zero-downtime swap; bounded GPU memory cost.
  3. **Shadow fleet (parallel deployment, traffic shift via service mesh).** Cleanest, but 2× GPU cost during swap.
- **Decision.** Dual-buffer load (option 2). New weights load into reserved memory bank; once `READY`, scheduler stops admitting to old; in-flight sequences drain (max 60 s); pointer flip; old buffer freed. Per-GPU operation, no cluster-level coordination.
- **Trade-off accepted.** ~25% of GPU memory reserved for the spare buffer when swap mode is enabled. Caps max batch size during the swap window.
- **Reversal cost.** Medium. Falling back to option (1) means accepting cold-start blast radius — possible, but kills the 99.95% target. Would force reversal only if dual-buffer races prove unreliable under load.

## 5. Failure modes & mitigations

| Failure | Detection | Mitigation | Owner |
|---|---|---|---|
| KV cache OOM under spike | `kv_cache_blocks_used / total > 0.9` for 5 min | Preempt lowest-priority sequences; per-tenant token-budget shed at gateway | scheduler |
| Speculative-decoding regression (acceptance < 1.3×) | `llm_spec_acceptance_ratio < 1.3` for 15 min | Auto-bypass speculation for affected request class; alert ML for draft-model retrain | engine |
| Model swap drain stuck | `llm_model_swap_drain_seconds > 180` | Force-evict draining sequences with 504; rollback pointer; page on-call | platform |
| Tokenizer OOM (long prompt flood) | Pod RSS > 80% | Reject `> max_prompt_tokens` at gateway; bump memory request | service |
| GPU thermal throttling | `nvidia_smi_temperature_gpu > 85` for 5 min | Migrate batch to cooler GPU via scheduler; alert fleet | infra |
| Per-tenant cost runaway | `tenant_tokens_per_min > 3× baseline` | Apply per-tenant token-rate shed; notify FinOps | gateway |

## 6. Open questions

- Cross-region replication for fine-tuned model weights: pull-on-demand vs. pre-warm? Affects cold p99 on tenant-private models.
- Prefill/decode disaggregation: split prefill and decode onto specialized GPU pools? Promising but doubles control-plane complexity.
- INT4 quantization at production quality: where does the quality cliff land for our model mix?
- KV cache offload to CPU/disaggregated memory: viable for long-context (>128k) workloads, but kernel support is immature.

---
*Last updated: 2026-05-21. Owner: p19-llm-serving team.*
