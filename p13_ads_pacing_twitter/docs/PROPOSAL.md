# Twitter-Style Ads Pacing Service — Proposal

> One-pager that answers: who needs this, how big is the prize, what infra leverage does the design unlock.

## 1. Business use case

**Problem.** Per-request pacing inside the ad serving monolith fetches budget/spend state on every ad opportunity. At 200k+ ad requests/sec this dominates KV traffic, makes pacing math run too frequently, and produces budget-overflow incidents when campaigns surge. We need a time-based, sharded pacing service that publishes pacing parameters periodically — and a packed experiment-data path to cut read traffic >60%.

**Primary users / consumers.** Ad serving (consumes pacing parameters), advertiser experience (predictable spend), finance (no overspend). Operators are the ads platform team.

**Existing alternatives.** Per-request pacing in monolith (status quo), bare token-bucket library (no campaign-aware logic), managed budget tooling (no fine-grained per-campaign control).

**Success criteria (12-month).** Pacing accuracy within ±2% of daily budget; budget overflow rate < 0.1%; experiment read traffic cut ≥60%; pacing decisions independent of per-request KV latency.

## 2. Opportunity sizing

| Layer | Definition | Value | Source / Assumption |
|---|---|---|---|
| **TAM** | Ad-tech pacing + budget infra | $15B | eMarketer 2026 ad-tech infra slice |
| **SAM** | Large-scale real-time bidding/serving | $4B | F500 advertisers + major ad networks |
| **SOM** | 3-year internal capture | $40M | Internal platform consolidation |
| **Internal value** | Reduced overspend + KV cost | $25M/yr | $15M overspend protection + $10M KV/cache savings |

**Demand signal.** Two ad serving stacks (display + video) have asked to outsource pacing; current pacing-related incidents (~3/month) directly traceable to per-request fetch latency.

## 3. Infra performance boost (quantified)

Baseline = per-request pacing in monolith with per-request remote read.

| Metric | Baseline | Target (this service) | Δ | How |
|---|---|---|---|---|
| Pacing accuracy (±% of budget) | ±8% | ±2% | -75% | 10 s time-based controller |
| Budget overflow rate | ~1% | <0.1% | -90% | Single-writer per shard via leader election |
| Remote ops / 1k requests | 1000 (1 per req) | 1 (read pacing snapshot) | -99.9% | Time-based publish + local cache |
| Experiment read traffic | 100% | <40% | -60%+ | Pack experiment data per campaign + prefetch |
| Pacing decision p99 | tied to KV p99 | < 1 ms (local) | + | Read from local snapshot |
| Availability | 99.5% | 99.95% | + | Shard-leader failover |

**Why these numbers are achievable.**
- Time-based controller recomputes per campaign every 10 s; publishes pacing params; serving reads local snapshot — kills per-request KV traffic.
- 24-way shard with single-writer (leader election) eliminates writer contention without losing per-campaign granularity.
- Packing experiment data per campaign + prefetching mirrors the published >60% remote-read reduction.

## 4. Risk & non-goals

- **Non-goals.** Not the bidding algorithm; not creative ranking; no real-time per-request budget overrides (manual override hook only).
- **Top risks.** Time-based controller staleness during traffic surges; leader election failover gaps; experiment-data packing schema drift.
- **Migration cost.** ~4 weeks per ad serving stack; need feature flag to A/B vs old per-request path.

## 5. Decision asks

- [ ] Headcount: 4 eng for 9 months (controller, sharding, experiment store, SRE).
- [ ] Budget: $600k for shard fleet + leader election infra.
- [ ] Cross-team dependency from: ad serving teams, experiment platform, finance reporting.

---
*Last updated: 2026-05-21. Owner: Ads Platform / Pacing.*
