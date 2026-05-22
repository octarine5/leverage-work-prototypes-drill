# Multi-Stage Ranking Prototype (Ads/Search Style)

This prototype demonstrates the blog-post blueprint: approximate an impossible perfect scorer under tight latency/cost budgets using a DAG-like multi-stage ranking stack (ensemble retrieval + continuous filtering).

## What’s Here
- `main.py`: synthetic catalog builder, baseline vs improved rankers, benchmark harness, printable comparison table.
- Baseline: single semantic retriever, filters late (shows the “Hero Retriever” and “filtering as afterthought” traps).
- Improved: pre-filter constraints, ensemble candidate sources (semantic + CF-ish + popularity) in parallel, merge/dedupe, cheap pre-score bound, continuous filtering, diversity-aware ordering.

## Quickstart
```bash
pip install numpy
python main.py
```
Output: a table of latency percentiles and average candidates scored for baseline vs improved (synthetic, assumptions noted in code).

## Design Notes (grounded in post)
- Latency target P99 ≈ 200ms forces approximations; full-catalog scoring is infeasible.
- Retrieval is an ensemble to avoid the “Hero Retriever” anti-pattern; sources run in parallel to mimic DAG reality.
- Filtering is continuous: before retrieval (shrinks search space) and after scoring (enforces constraints/business rules).
- Scoring is bounded via k-merge to cap cost; ordering adds light diversity to reflect final page logic.

## Benchmarks to Report
- Metrics: P50/P95/P99/avg latency (ms) and avg candidates scored.
- Workload: 2k synthetic requests; half impose in-stock/open-now constraints to surface pre-filter gains.
- Expectation: improved should lower tail latency and candidates scored relative to baseline (directional, synthetic).

## Flashcard Snippets
- Problem: perfect scoring every item is infeasible vs P99 ~200ms → need cascading approximations.
- Trade-off: relevance vs latency vs cost; cannot maximize all three.
- Reality: production looks like a DAG, not a simple funnel; retrieval sources should be an ensemble.
- Anti-pattern: “Hero Retriever” (single vector search) → blind spots, cold-start weakness, feedback loops.
- Filtering: do it early and often; late filtering wastes expensive candidate generation/scoring.
- Specialized rankers: different candidate pools/objectives (cold start, ads) need tailored rankers/features.
