# Netflix-Style Ads Event Processing Pipeline — Proposal

> One-pager that answers: who needs this, how big is the prize, what infra leverage does the design unlock.

## 1. Business use case

**Problem.** Today every downstream consumer (frequency capping, metrics, vendor callbacks, billing) decrypts, parses, and enriches the ads event token independently. Tokens are huge (10+ embedded trackers), the per-consumer decrypt/enrich work is redundant, and adding a new consumer means another ground-up integration. Latency suffers, client cache pressure rises, and we can't ship new tracker types without re-cutting every consumer.

**Primary users / consumers.** Ads measurement team, frequency-cap service, advertiser-facing reporting, third-party vendor callback (MOAT, IAS, DoubleVerify, etc.). Operators are the ads platform team.

**Existing alternatives.** Per-consumer parsing (today's pain), opaque token only (loses observability), forward-everything via Kafka without registry (smaller fix; doesn't reduce work).

**Success criteria (12-month).** ≥5x ingestion-throughput improvement vs baseline; client-cached token size cut ≥70%; one publisher decrypt/enrich for all consumers; new vendor onboarded in 1 sprint without touching producer.

## 2. Opportunity sizing

| Layer | Definition | Value | Source / Assumption |
|---|---|---|---|
| **TAM** | Ad-tech event/measurement infra | $40B | eMarketer 2026 ad measurement spend |
| **SAM** | Streaming/CTV ad measurement at scale | $8B | Streaming + CTV slice |
| **SOM** | 3-year internal capture | $60M | Internal ads platform cost reduction |
| **Internal value** | Throughput + reduced engineering cost | $15M/yr | $9M ingest cost cut + 6 FTE saved on per-vendor integration |

**Demand signal.** 4 internal teams + 3 third-party vendors signed up to consume the unified event stream; ad traffic growing 30% YoY makes per-event cost critical.

## 3. Infra performance boost (quantified)

Baseline = per-consumer parse/enrich/hash; large opaque tokens.

| Metric | Baseline | Target (this service) | Δ | How |
|---|---|---|---|---|
| Event ingestion lag p99 | 8 s | < 2 s | -75% | Centralized publisher + small reference tokens |
| Pipeline throughput | 50k events/s | 250k events/s | +5x | Single decrypt/enrich, fan-out to consumers |
| Client-cached token size | 4 KB | 1 KB | -75% | Reference token + registry lookup |
| Time to onboard new consumer | ~6 weeks | <1 week | -85% | Consume unified event topic |
| Cost per 1B events | $80 | $30 | -63% | Less duplicated CPU/network |
| Availability | 99.5% | 99.95% | + | Registry HA + topic replication |

**Why these numbers are achievable.**
- Decrypt + enrich happens once in the publisher, not per consumer; the prototype shows a 5x speedup at realistic tracker count.
- Reference tokens + Ads Metadata Registry decouple client-side token size from tracker explosion.
- Consumers subscribe to a unified event topic; adding one is a topic-consumer change, not a producer change.

## 4. Risk & non-goals

- **Non-goals.** Not the ads serving stack itself; not the click attribution model; no replacement of vendor SDKs.
- **Top risks.** Registry HA (it becomes a tier-1 dependency); reference-token invalidation on registry mutation; consumer schema drift.
- **Migration cost.** ~4 weeks per consumer to switch token parsing; coordinated registry rollout.

## 5. Decision asks

- [ ] Headcount: 4 eng for 9 months (publisher, registry, consumer SDK, SRE).
- [ ] Budget: $700k for Kafka topic scale + registry KV.
- [ ] Cross-team dependency from: every consumer team + ads producer.

---
*Last updated: 2026-05-21. Owner: Ads Platform / Measurement.*
