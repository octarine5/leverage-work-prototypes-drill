# TikTok-Style Video LLM Batch on Inferentia2 — Proposal

> One-pager that answers: who needs this, how big is the prize, what infra leverage does the design unlock.

## 1. Business use case

**Problem.** We need to scan billions of videos per day for guideline violations using a fine-tuned middle-sized multimodal LLM. A naive GPU deployment is cost-prohibitive at this scale; we need a path that holds latency requirements but cuts inference cost ~50%. Inferentia2 (Inf2) + AWS Neuron, combined with tensor parallelism, static batching, INT8 quantization, repeated-n-gram filtering, and replica packing per `inf2.48xlarge` is the playbook.

**Primary users / consumers.** Trust & Safety classification, content moderation pipelines, ad-creative review. Operators are the ML platform / safety infra team.

**Existing alternatives.** GPU inference (cost), CPU (way too slow on multimodal), managed services (no fit on creative/Trust-and-Safety throughput), Bedrock/Vertex (no fit on cost target).

**Success criteria (12-month).** ~50% inference cost reduction vs GPU baseline; p99 < 200 ms per video at sustained scale; daily batch throughput ≥ 5B videos; queue depth < 30 min at peak.

## 2. Opportunity sizing

| Layer | Definition | Value | Source / Assumption |
|---|---|---|---|
| **TAM** | LLM inference + Trust & Safety infra | $30B | IDC 2026 LLM inference forecast + T&S infra slice |
| **SAM** | Large multimodal moderation at scale | $5B | UGC platforms with billions-of-items daily |
| **SOM** | 3-year internal capture | $80M | Internal moderation cost reduction |
| **Internal value** | Cost saved + risk avoided | $50M/yr | $35M Inf2 vs GPU cost cut + $15M policy-violation risk avoidance |

**Demand signal.** Safety pipeline already throttled by inference cost; ad creative review queue blocked by latency.

## 3. Infra performance boost (quantified)

Baseline = GPU inference of same model class with dynamic batching, FP16.

| Metric | Baseline (GPU) | Target (this service, Inf2) | Δ | How |
|---|---|---|---|---|
| Inference cost / 1M videos | $100 | $50 | -50% | Inf2 + replica packing + INT8 |
| Latency p99 | 220 ms | < 200 ms | -9% | Static batching + tensor parallel |
| Batch throughput / day | 2B | ≥ 5B | +2.5x | Replica packing on inf2.48xlarge |
| Queue depth at peak | 90 min | < 30 min | -67% | Higher throughput per node |
| Replicas per node | 1 | 4-8 | +4-8x | Fit-on-accelerator goal |
| Cost per replica | high | low | + | INT8 + n-gram filter |

**Why these numbers are achievable.**
- Inferentia2 + Neuron tooling is purpose-built for transformer inference; the post's own 50% cost reduction is the empirical anchor.
- INT8 quantization (from FP16/BF16) cuts memory ~2x without measurable accuracy loss for this model class.
- Static batching with fixed sequence buckets {256, 512, 1024} enables Neuron's optimized kernels.
- Repeated-n-gram filtering reduces wasted inference cycles on degenerate outputs.

## 4. Risk & non-goals

- **Non-goals.** Not training infra; not a generic LLM serving platform; no real-time interactive use (batch only in v1).
- **Top risks.** Neuron toolchain churn; quantization accuracy drift on new model versions; replica packing memory-pressure failures.
- **Migration cost.** ~6 weeks model port to Neuron + revalidation; auto-bench grid sweep per release.

## 5. Decision asks

- [ ] Headcount: 5 eng for 9 months (Neuron / kernel, batcher, eval, SRE, capacity).
- [ ] Budget: $5M for Inf2 capacity + eval cluster.
- [ ] Cross-team dependency from: T&S model owners, moderation pipeline, AWS account team.

---
*Last updated: 2026-05-21. Owner: ML Platform / Inferentia.*
