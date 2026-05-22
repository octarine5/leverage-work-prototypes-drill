# PRODUCT.md — p19 LLM Serving

> Status: Wave-3 prototype. HTTP layer real; LLM engine stubbed.
> Owner: Inference Platform. Last reviewed: 2026-05-21.

## 1. Problem

Application teams need an OpenAI-compatible inference endpoint they can hit
from existing SDKs, without paying per-token to external providers and without
re-implementing scheduling / batching / KV cache management themselves.

Today, three pain points dominate:

1. **Provider lock-in cost.** Every prompt to an external API is metered.
   For high-volume internal use cases (RAG, agentic loops, batch eval) the
   line item dominates inference spend.
2. **Naive self-hosting underutilizes GPUs.** Static batching leaves H100s at
   25–40% utilization; per-request KV allocation fragments memory and caps
   concurrency well below theoretical.
3. **No production runway.** Most OSS serving prototypes lack observability,
   live model swap, multi-tenant isolation, and a credible SLO story.

## 2. Personas

| Persona | Goal | Top concern |
|---|---|---|
| **ML platform engineer** | Operate the service at 99.9% with bounded GPU spend | Saturation control, model lifecycle (load / swap / drain), KV cache eviction storms |
| **Application developer (LLM API consumer)** | Drop-in replace `openai.ChatCompletion.create(...)` against an internal URL | Strict OpenAI-schema compatibility, predictable TTFT, streaming SSE that just works |
| **FinOps / capacity owner** | Forecast and chargeback GPU spend per tenant | `tokens_in / tokens_out` accounting per tenant, idle-GPU alerts, model-mix shifts |

## 3. Top Features

| # | Feature | Why it matters | Slice |
|---|---|---|---|
| F1 | **OpenAI-compatible API** (`/v1/chat/completions`, `/v1/completions`, `/v1/embeddings`, `/v1/models`) | Zero-cost migration from external providers; existing client libs work unchanged | Wave-3 ✅ (stub responses) |
| F2 | **Continuous batching** | 3–5× throughput vs. static batching; keeps GPUs saturated under bursty traffic | Wave-4 — scheduler module |
| F3 | **Paged KV cache** | 2–4× concurrency lift; eliminates per-request memory fragmentation | Wave-4 — kv_cache module |
| F4 | **Speculative decoding** | 1.5–2× single-stream throughput on long generations via small draft model | Wave-5 |
| F5 | **Live model swap** | Roll out a new fine-tune without dropping in-flight sequences; drain-then-swap with `<5s` p99 stall | Wave-5 — `/admin/models/*` |
| F6 | **Per-tenant token accounting + quotas** | Required for chargeback and abuse containment | Wave-4 (metric labels in place) |
| F7 | **Observability built-in** | Prometheus metrics for TTFT, inter-token latency, KV occupancy, spec acceptance | Wave-3 ✅ |

## 4. Non-goals (for this prototype)

- Training, fine-tuning, or LoRA hot-merging — outside scope.
- Multi-modal (vision/audio) endpoints — text only.
- Multi-cluster failover / geo-routing — handled by upstream gateway.
- Per-prompt safety filtering — composed in by callers.

## 5. KPIs

| Metric | Target | Measured via |
|---|---|---|
| TTFT p99 (short prompt, decode≤32) | < 500 ms | `llm_ttft_seconds` |
| Inter-token p99 (steady-state decode) | < 50 ms | `llm_intertoken_seconds` |
| Request error rate | < 0.05% | `http_requests_total{status=~"5.."}` |
| GPU utilization at p95 traffic | > 75% | DCGM exporter |
| Tokens/sec/GPU (Llama-3-8B, fp16) | > 2,500 | `llm_tokens_generated_total` rate |
| Model swap drain time (p99) | < 5 s | `llm_model_swap_drain_seconds` |
| Spec decode acceptance ratio | > 1.6 | `llm_spec_acceptance_ratio` |

## 6. Tenets

1. **OpenAI schema is sacred.** Breaking the wire format is never an option;
   we only add fields under documented `x-` extensions.
2. **The HTTP layer is real before the engine is real.** Routes, metrics,
   admin APIs, and SLO gates ship first against a stub so consumers can
   integrate in parallel with engine work.
3. **GPU saturation > request fairness.** Continuous batching prioritises
   keeping the device busy; fairness is layered via tenant queues, not by
   sacrificing throughput.
4. **Observability is non-optional.** Every code path emits a labelled
   metric; no PR merges without it.

## 7. Release shape

| Wave | Deliverable |
|---|---|
| Wave-3 (now) | HTTP shell + observability + load harness + runbooks |
| Wave-4 | Real scheduler (continuous batching), paged KV, multi-tenant accounting |
| Wave-5 | Speculative decoding, live model swap, GA SLO gate in CI |
