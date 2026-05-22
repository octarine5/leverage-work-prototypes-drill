# Multi-Stage Ads/Search Ranking Architecture — Design Doc

Status: design prototype; productionization scaffolding deferred.
Companion to `PROPOSAL.md`. Covers the four engineering anchors:
**(1) Service KPIs** · **(2) Interface** · **(3) Modules** · **(4) Key design decisions**.

## 1. Service KPIs (SLOs / SLIs)

| Tier | Metric | Target | Measurement | Error budget | Alert at |
|---|---|---|---|---|---|
| Latency | ranking p50 | < 60 ms | `ranking_seconds{quantile="0.5"}` | — | > 120 ms |
| Latency | ranking p99 | < 200 ms | `ranking_seconds{quantile="0.99"}` | 0.1% | > 400 ms |
| Quality | offline AUC | ≥ 0.85 | weekly offline eval | 1 pp | < 0.83 |
| Quality | candidates scored | < 2k mean | counter / requests | — | > 4k |
| Throughput | sustained QPS | ≥ 50k | `rate(requests_total[1m])` | — | < 80% |
| Coverage | cold-start hit rate | ≥ 70% | eval suite | — | < 50% |
| Cost | $ / 1M rankings | < $12 | (compute$) / rankings | — | > $20 |
| Availability | success rate | ≥ 99.9% | `1 - 5xx/total` | 43 min/mo | < 99.5% |

**SLO derivation.** p99 200 ms is a hard product constraint. AUC≥0.85 anchors to the offline upper bound from full scoring. Cold-start coverage 70% from ensemble inclusion of CF + popularity sources.

## 2. Interface

### 2.1 REST API (sketch from `main.py`)

| Method | Path | Purpose | Request | Response | Errors |
|---|---|---|---|---|---|
| GET | `/health` | Liveness | — | `{"status":"ok"}` | 503 |
| POST | `/v1/rank` | Run ranking DAG | `{user, ctx, constraints, k}` | `{items[k]: [{id, score, debug}]}` | 4xx |
| GET | `/v1/dag/{surface}` | Inspect DAG config for surface | — | `DagSpec` | 404 |
| POST | `/v1/dag/{surface}` | Deploy new DAG (versioned) | `DagSpec` | `{version}` | 409 |
| GET | `/metrics` | Prometheus | — | text/plain | — |

### 2.2 Event interface

| Topic / Stream | Direction | Schema | Partition key | Retention |
|---|---|---|---|---|
| `ranking.audit` | out | sampled `{req_id, dag_v, stages[], items[]}` | dag_v | 30 d |
| `ranking.metrics` | out | per-stage timer/counter | surface | 7 d |

### 2.3 Backwards-compatibility policy

- DAG spec versioned; flip per surface.
- Item id schema stable across surfaces.
- API additive within major.

## 3. Module map

Sketched from `main.py`:

```
src/ranking/
├── dag.py              # DAG executor (parallel branches, sync points)
├── prefilter.py        # eligibility/in-stock/open-now constraints
├── retrieval/
│   ├── semantic.py     # vector recall
│   ├── cf.py           # collaborative recall
│   └── popularity.py   # popularity / business rules
├── merge.py            # dedupe + k-merge cap
├── pre_score.py        # cheap bound
├── score.py            # heavy scorer
├── continuous_filter.py # post-score eligibility
├── diversity.py        # diversity-aware ordering
└── benchmark.py        # baseline (Hero) vs improved (DAG)
```

| Module | Responsibility | Stable contract | Notes |
|---|---|---|---|
| `dag.py` | Execute stages w/ parallelism | DagSpec schema | Versioned |
| `prefilter.py` | Constraint application | `apply(constraints, pool)` | Cheap |
| `retrieval/*` | Candidate sources | uniform `(query)→[items]` | Pluggable |
| `merge.py` | Dedup + cap | `merge(streams, k)` | Bounded cost |
| `score.py` | Heavy model | static signature | Versioned |
| `continuous_filter.py` | Late-stage eligibility | post-score gate | Avoids waste at top of funnel |
| `diversity.py` | Final ordering | configurable diversity | Per-surface tuned |

Dependency direction: `dag → prefilter → retrieval/* → merge → pre_score → score → continuous_filter → diversity`. No back-edges.

## 4. Key design decisions (ADR-lite)

### ADR-001 — Ensemble retrieval over Hero Retriever

- **Context.** Single dense retriever blinds us to cold-start, business-rule, and feedback-loop failures.
- **Options considered.**
  1. Single semantic retriever (baseline).
  2. Ensemble of semantic + CF + popularity in parallel.
  3. Per-surface custom retrieval stacks.
- **Decision.** Option 2 — parallel ensemble; per-surface only blend weights differ.
- **Trade-off accepted.** More retrieval QPS load; harder to attribute quality wins to a single source.
- **Reversal cost.** Medium — DAG keeps original retriever as one branch.

### ADR-002 — Continuous filtering (pre and post)

- **Context.** Late filtering wasted expensive scoring on ineligible candidates.
- **Options considered.**
  1. End-of-pipeline filter (baseline).
  2. Pre-retrieval filter only.
  3. Continuous: pre-retrieval + post-score.
- **Decision.** Option 3 — filter at every cheap boundary.
- **Trade-off accepted.** Filter logic distributed across stages; testing more complex.
- **Reversal cost.** Low.

### ADR-003 — k-merge cap before heavy scoring

- **Context.** Heavy scoring cost is linear in candidate count; we must cap it to hit p99.
- **Options considered.**
  1. Score all candidates.
  2. Per-source top-k then merge.
  3. Global k-merge after cheap pre-score.
- **Decision.** Option 3 — pre-score → global k-merge → score top-k only.
- **Trade-off accepted.** Pre-score must be cheap and reasonably ranked-correlated with full score.
- **Reversal cost.** Low.

## 5. Failure modes & mitigations

| Failure | Detection | Mitigation | Owner |
|---|---|---|---|
| Retrieval branch down | branch_error rate | DAG continues with remaining branches | service |
| Score model regression | offline AUC alert | rollback DAG version | ML |
| k-cap too low → quality loss | offline eval | tune per-surface | ML |
| Pre-filter too aggressive | coverage drop | relax constraints | service |
| Diversity over-rotates | engagement drop | tune weight; canary | service |

## 6. Open questions

- Per-surface blend tuning — manual or learned weights?
- When does pre-score become its own heavy stage and need its own cap?

---
*Last updated: 2026-05-21. Owner: Ranking Platform.*
