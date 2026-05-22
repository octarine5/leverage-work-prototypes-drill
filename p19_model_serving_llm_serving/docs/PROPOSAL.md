# p19-llm-serving — Proposal

> One-pager that answers: who needs this, how big is the prize, what infra leverage does the design unlock.

## 1. Business use case

**Problem.** Enterprise LLM inference today is either bottlenecked on naive static-batching servers (GPUs idling 40–60% of wall-clock while waiting for the slowest decode in a batch) or paid through managed endpoints at $/1M tokens that scale poorly past mid-volume. Teams ship features, get token spend blowups, and have no per-tenant cost attribution or graceful degradation when a model spikes. `p19-llm-serving` is a self-hosted LLM serving layer that targets the missing middle: continuous batching, paged KV cache, speculative decoding, and live model swap behind a single OpenAI-compatible HTTP surface.

**Primary users / consumers.** Internal application teams (chat, agent, RAG, code-assist surfaces) that need OpenAI-shaped endpoints with predictable token-level latency. Secondary: ML platform team running shared GPU fleet, finance for per-tenant cost reporting.

**Existing alternatives.** vLLM/SGLang/TGI as OSS engines (great kernels, weak multi-model routing and ops), Triton + TensorRT-LLM (high perf, heavyweight to operate), managed Bedrock/Vertex/SageMaker (excellent latency, $$ at scale, no fine-tuned model support, weak tenant isolation). None ship the combo we need: production-grade serving with multi-tenant routing, hot model swap, and burnable error budgets.

**Success criteria (12-month).** 80% of internal LLM traffic routed via this platform. TTFT p99 < 500 ms sustained at 1k tokens/sec/GPU. Cost/1M output tokens at 45% of the equivalent Bedrock Sonnet-class call. Availability ≥ 99.95% (≈22 min/mo budget).

## 2. Opportunity sizing

| Layer | Definition | Value | Source / Assumption |
|---|---|---|---|
| **TAM** | Global LLM inference compute market | $80B by 2028 | IDC AI Infra forecast 2025–2028; assumes 55% CAGR on inference vs. training as workloads productionize |
| **SAM** | Enterprise self-hosted / hybrid LLM serving (excludes pure consumer SaaS) | $15B | ~19% of TAM; bottoms-up from F2000 inference spend (~7.5M GPUs × $2k/yr serving software TCO attribution) |
| **SOM** | Realistically capturable in 3 years | $80M | 0.53% of SAM; built on 5 design-partner accounts at avg $4M ARR + reseller pipeline through cloud GPU partners |
| **Internal value** | Eng-hours saved + GPU cost avoided | $12M/yr | $7M GPU cost avoided via 3× throughput uplift on 800 H100s; $5M eng-time by retiring 6 in-house single-model servers (10 FTE @ $250k offset, partial reclaim) |

**Demand signal.** 4 internal teams (chat, agent, RAG, code-assist) generating combined 2.4B tokens/day on a patchwork of vLLM forks; 2 design-partner enterprises signed for 90-day pilot; GPU-fleet team has committed 96 H100s on a co-tenancy basis.

## 3. Infra performance boost (quantified)

Baseline = current in-house single-model TGI deployment + static batching. Target = what this service unlocks.

| Metric | Baseline | Target (this service) | Δ | How |
|---|---|---|---|---|
| TTFT p99 (first token) | 1100 ms | 500 ms | -55% | Continuous batching + prefix cache hit on 35% of agent traffic; admit-on-arrival policy |
| Per-token p99 (steady) | 95 ms | 50 ms | -47% | PagedAttention KV cache, speculative decoding with draft model (~2.5× acceptance) |
| Throughput per GPU | 320 tokens/sec | 1000 tokens/sec | +3.1× | Continuous batching + KV paging cuts padding waste; batch-size grows from 8→48 effective |
| Cost per 1M output tokens | $2.40 | $1.08 | -55% | Throughput uplift × better GPU util → $/token follows $/GPU-hour ÷ tokens/hour |
| GPU utilization (decode SM) | 42% | 72% | +30 pp | Bin-packed decode batches; eliminate idle slots from static padding |
| Availability | 99.5% | 99.95% | +0.45 pp | Live model swap (no cold-start drain), preemption-resistant scheduler, graceful degrade |

**Why these numbers are achievable.**
- Continuous batching alone delivers 2–4× throughput at iso-latency in published vLLM/Orca results; our 3× target lands mid-band.
- PagedAttention removes the 60–80% memory fragmentation that caps batch size on static allocators (vLLM SOSP'23 reports ~4× more concurrent sequences).
- Speculative decoding with a 1B draft model + 70B target lifts effective tokens/step from 1.0 → 2.3–2.7 in our internal traces; we book 2.5.

## 4. Risk & non-goals

- **Non-goals (v1).** No multi-region active-active. No fine-tuning runtime (training stays in p21). No support for >128k context in the first quarter. No streaming function-call orchestration (deferred to agent platform).
- **Top risks.**
  - GPU supply: H100/H200 lead times bite throughput targets if we cannot land the 96-GPU allocation by Q3.
  - Speculative-decoding acceptance rate is workload-dependent; risk that agent traffic with structured outputs gets <1.5× and the target slips.
  - KV-cache eviction under spike traffic can cause tail-latency cliffs we do not see in synthetic tests.
- **Migration cost.** OpenAI-compatible surface keeps client migration to a base-URL flip and a model-name remap. Estimate 1 eng-week per consuming team × 4 teams = 1 mo of cross-team effort.

## 5. Decision asks

- [ ] Headcount: 4 eng (2 systems, 1 ML perf, 1 SRE) for 9 months.
- [ ] Budget: $3.2M for GPU capacity (96 × H100 hours at $3.50/hr × 12 mo) + $200k for staging + observability stack.
- [ ] Cross-team dependency from: ML Platform (model registry handoff), GPU Fleet (capacity), SRE (paging + on-call rotation).

---
*Last updated: 2026-05-21. Owner: p19-llm-serving team.*
