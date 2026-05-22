# Multi-Stage Ads/Search Ranking Architecture — Proposal

> One-pager that answers: who needs this, how big is the prize, what infra leverage does the design unlock.

## 1. Business use case

**Problem.** A perfect scorer over a 50M-item catalog under a 200 ms p99 budget is mathematically impossible. Today's single-retriever "Hero Retriever" pattern produces blind spots, cold-start failures, and feedback loops; filtering is an afterthought, so we waste expensive scoring on candidates that get dropped at the end. We need a cascading multi-stage ranking architecture: pre-filter → ensemble retrieval → cheap pre-score → bounded heavy scoring → continuous filter → diversity-aware order.

**Primary users / consumers.** Ads ranking, search ranking, recommendation surfaces. Operators are the ranking platform team.

**Existing alternatives.** Single dense-retriever monolith (today's pain), full-catalog scoring (infeasible at latency), Vespa/managed (less control over DAG shape), per-team bespoke pipelines (drift).

**Success criteria (12-month).** Ranking p99 < 200 ms; AUC ≥ 0.85 (within 1% of full-scoring upper bound); reduce candidates scored by ≥5x without quality regression; one DAG framework powering ads + search + recs.

## 2. Opportunity sizing

| Layer | Definition | Value | Source / Assumption |
|---|---|---|---|
| **TAM** | Real-time ads + search ranking infra | $100B | eMarketer 2026 (digital ads ~$700B, ranking infra slice ~15%) |
| **SAM** | Self-hosted multi-stage ranking platforms | $20B | Big-tech + F500 retailer slice |
| **SOM** | 3-year capture | $120M | Internal cross-surface consolidation + design partner |
| **Internal value** | Revenue lift + compute savings | $60M/yr | $35M revenue lift (better AUC) + $25M compute cut |

**Demand signal.** Ads, search, related-content all want a shared DAG framework; consolidated infra would replace 3 per-team stacks.

## 3. Infra performance boost (quantified)

Baseline = single semantic retriever, full-catalog scoring, late filtering.

| Metric | Baseline | Target (this service) | Δ | How |
|---|---|---|---|---|
| Ranking p99 | 600 ms | < 200 ms | -67% | Pre-filter + bounded scoring |
| Candidates scored | ~10k | < 2k | -80% | k-merge cap after retrieval |
| AUC (offline eval) | 0.82 | ≥ 0.85 | +3 pp | Ensemble retrieval kills blind spots |
| Cold-start coverage | weak | strong | + | CF-ish + popularity sources in ensemble |
| Cost per 1M rankings | $30 | $12 | -60% | Less heavy scoring |
| Quality regressions / mo | ~3 | <1 | + | Continuous filter + shared DAG |

**Why these numbers are achievable.**
- Pre-filter on in-stock/open-now/eligibility shrinks the retrieval search space before any model runs.
- Ensemble retrieval (semantic + collaborative + popularity) avoids the Hero Retriever blind spots.
- k-merge bounds candidate count entering heavy scoring; this is the latency floor lever.
- Continuous filtering between stages prevents wasted compute on ineligible candidates.

## 4. Risk & non-goals

- **Non-goals.** Not building the underlying retrievers (we orchestrate); no online-learning loop in v1; no per-surface UX layout.
- **Top risks.** Ensemble blend tuning becomes a per-surface art project; DAG runtime ops burden; cross-team feature consistency.
- **Migration cost.** ~6 weeks per surface to refactor; long offline-eval validation window.

## 5. Decision asks

- [ ] Headcount: 6 eng for 12 months (DAG runtime, ensemble blender, eval harness, SRE).
- [ ] Budget: $3M for retrieval-stage capacity expansion + eval cluster.
- [ ] Cross-team dependency from: feature platform, ML training, ads + search surface teams.

---
*Last updated: 2026-05-21. Owner: Ranking Platform.*
