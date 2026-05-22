# Michelangelo-Style Large-Scale ML Platform — Proposal

> One-pager that answers: who needs this, how big is the prize, what infra leverage does the design unlock.

## 1. Business use case

**Problem.** Hundreds of ML models across pricing, recsys, fraud, and ETA each ship their own feature pipelines, leading to training/serving drift, per-team Cassandra clusters, and ad-hoc deployment processes. Per-request feature computation at serving time is a latency floor we can't beat; rolling out new models is risky because there's no shared registry or A/B routing primitive.

**Primary users / consumers.** ~80 internal ML teams (pricing, marketplace, fraud, search, ads, support). Operators are the ML platform team.

**Existing alternatives.** Per-team feature stores + serving stacks (today; high duplication), Feast (OSS feature store but not Uber-scale-tuned), SageMaker/Vertex (not viable for the throughput/cost target), Databricks Feature Store (data plane mismatch).

**Success criteria (12-month).** 80% of online inference traffic served via the platform; serving p99 < 30 ms; train/serve feature parity violations down 90%; multi-model rollout via UUID+tag with zero downtime.

## 2. Opportunity sizing

| Layer | Definition | Value | Source / Assumption |
|---|---|---|---|
| **TAM** | Large-scale ML platform tooling | $25B | Gartner ML Ops + feature store + serving forecast |
| **SAM** | Enterprise self-hosted ML platforms | $6B | F500 + tech-platform slice |
| **SOM** | 3-year capture | $90M | Internal cross-team consolidation, design-partner export |
| **Internal value** | Eng time + infra consolidation + model quality | $40M/yr | 20 FTE saved on per-team plumbing + 30% infra consolidation + revenue lift from faster model iteration |

**Demand signal.** Pricing, fraud, and recsys teams have signed up; combined they represent 60% of online inference QPS.

## 3. Infra performance boost (quantified)

Baseline = per-team feature computation at request time + per-team serving stack.

| Metric | Baseline | Target (this service) | Δ | How |
|---|---|---|---|---|
| Serving latency p99 | 80 ms | <30 ms | -63% | Feature Store fetch vs per-request scan |
| Throughput per serving box | 200 QPS | 800 QPS | +4x | Multi-model container + shared cache |
| Train/serve parity violations | ~10/month | <1/month | -90% | Shared DSL compiled once |
| Training launch latency | 2-15 min | <60 s | -80% | Shared job templates + warm pools |
| Multi-tenant GPU util | 35% | 70% | +35 pp | Shared serving containers, UUID/tag routing |
| Cost per 1M inferences | $1.20 | $0.50 | -58% | Consolidation + cache hit ratio |

**Why these numbers are achievable.**
- Serving reads pre-computed features from KV (`avg_prep_1h` etc.) instead of scanning raw events — the prototype shows p50 drops by an order of magnitude.
- Shared DSL means the same expression list compiles for training and serving — drift is structurally impossible at the DSL level.
- Multi-model container with UUID + tag routing lets us share GPU/CPU resources and do safe canaries.

## 4. Risk & non-goals

- **Non-goals.** No model training framework itself (we use existing PyTorch/TF stacks); no AutoML in v1; no offline feature backfill scheduler (uses existing batch infra).
- **Top risks.** Feature Store cold-start latency under scale-out; DSL expressiveness ceiling forcing custom UDFs; multi-tenant noisy-neighbor on serving containers.
- **Migration cost.** ~3-4 weeks per team to migrate features + retrain + revalidate offline metrics.

## 5. Decision asks

- [ ] Headcount: 10 eng for 12 months (feature store, serving, registry, SDK, SRE).
- [ ] Budget: $4M for KV store scale-up + GPU/CPU serving fleet.
- [ ] Cross-team dependency from: every ML team consuming the platform.

---
*Last updated: 2026-05-21. Owner: ML Platform.*
