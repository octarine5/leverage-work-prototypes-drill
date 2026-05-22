# SDLC.md — Multi-Stage Ads Ranking DAG

> How we develop, ship, operate, and retire DAG changes. Companion to `DESIGN.md` (the what) and `PRODUCT.md` (the who). Personas: **ads ranking ML eng** (the change author), **infra team** (release/operate), **FinOps** (cost gate).

## 1. SDLC at a glance

```
   propose ─► design ─► impl ─► test ─► canary ─► rollout ─► operate ─► retire
     │         │        │       │        │          │           │          │
   ML eng    ML eng   ML eng   ML eng   Infra+ML   Infra      Infra     Platform
                              FinOps               FinOps    FinOps      PM
```

Every stage has one owner-of-record and explicit exit gates. No "owner-of-everything" — that is the anti-pattern this SDLC kills.

## 2. Stages, gates, artifacts

| Stage | Owner | Inputs | Exit gate (must pass) | Artifact produced |
|---|---|---|---|---|
| Propose | ML eng | Surface need; problem note | PM review; problem framed in JTBD | `PROPOSAL.md` patch |
| Design | ML eng | Proposal | ADR-lite approved by infra + FinOps reviewer | `DESIGN.md` ADR patch + DAG spec draft |
| Impl | ML eng | Design | Lint + unit tests + integration tests pass; coverage on changed nodes ≥ 80% | code + tests |
| Test (offline) | ML eng | Impl | Offline AUC ≥ baseline (or quality-neutral with cost win); `candidates_scored` within budget | eval report |
| Canary | Infra + ML eng | Test pass | 1% traffic for ≥ 24 h: p99 < SLO, error < 0.1%, AUC no-regression, $/1M no-regression | canary report |
| Rollout | Infra | Canary pass | Staged 10% → 50% → 100% with each step held ≥ 4 h; rollback rehearsed | release tag |
| Operate | Infra | Live system | SLOs green; on-call runbook current | weekly SLO report |
| Retire | Platform PM | Replaced/superseded | Successor live ≥ 30 d; usage = 0 | deprecation note |

## 3. Branching & versioning

- `main` is always shippable. Feature branches off `main`: `feat/<surface>/<node>` (e.g., `feat/ads/cf-retriever-v2`).
- DAG specs are versioned per surface: `dag/ads@v17`. Two versions can coexist (canary + prod).
- Score-model artifacts are versioned independently: `score/ads@m42`. DAG references model by version, never "latest".
- Backward compatibility: API additive within major version; DAG-spec migrations require dual-write window.

## 4. Test pyramid

| Layer | What | Who runs | When |
|---|---|---|---|
| Unit | Per-node logic (prefilter, retriever, scorer, diversity) | ML eng | every commit |
| Component | One DAG-node end-to-end in isolation | ML eng | every commit |
| Integration | Full DAG against fixture catalog | ML eng | every PR |
| Offline eval | DAG vs. baseline AUC + cost on snapshot | ML eng | nightly + pre-merge to `main` |
| Load (synthetic) | DAG at target QPS; Locust harness | Infra | weekly + pre-canary |
| Online A/B | DAG vs. prod on 1% live traffic | Infra + ML eng | canary stage |
| Chaos | Branch failure, slow retriever, GPU eviction | Infra | quarterly + before major rollout |

## 5. Canary protocol (concrete)

1. Deploy candidate DAG version alongside prod, isolate by surface×DAG-version.
2. Route 1% of surface traffic; hold ≥ 24 h.
3. Watch panels: p50/p99, branch error, AUC delta, `candidates_scored` delta, $/1M delta.
4. **Auto-rollback if any:** p99 > SLO+20% (5-min window), error > 0.5%, AUC drop > 1 pp, cost up > 25%.
5. If clean → 10% → 50% → 100% with ≥ 4 h hold each.
6. Post-rollout retro within 1 wk; learnings into runbook.

## 6. Observability & ops

- **Metrics (Prometheus):** `ranking_seconds_bucket`, `ranking_stage_seconds_bucket{stage}`, `branch_errors_total{branch}`, `candidates_scored_total`, `score_gpu_seconds_total`, `dag_version_info`.
- **Traces (OTel):** one span per DAG stage; parent span per request.
- **Logs:** structured JSON; sample request audit to `ranking.audit` topic.
- **Dashboards:** ML eng (quality + per-stage latency), Infra (SLOs + capacity), FinOps (cost per surface×version).
- **Alerts:** p99 SLO burn, branch breaker trips, AUC drift, candidates_scored 2x baseline (FinOps).

## 7. Runbook quick-reference

| Symptom | First action | Owner |
|---|---|---|
| p99 SLO burn | Check per-stage latency; pin to last green DAG version | Infra |
| Retrieval branch errors > 1% | Confirm breaker opened; check upstream candidate store | Infra |
| AUC drift alert | Compare score-model version; roll back score model not DAG | ML eng |
| $/1M up > 25% | Check `candidates_scored` and score-stage GPU sec | FinOps + ML eng |
| Diversity collapse complaint | Tune diversity weight; if surface-specific, hot-flip config | ML eng |

## 8. Change-management RACI

| Activity | ML eng | Infra | FinOps | Platform PM |
|---|---|---|---|---|
| New retriever node | R/A | C | I | I |
| DAG-spec change for a surface | R/A | C | C | I |
| Score-model bump | R/A | C | I | I |
| Capacity / QPS plan change | C | R/A | C | I |
| Cost attribution model | C | C | R/A | I |
| Deprecate a surface DAG | C | C | I | R/A |

R = responsible, A = accountable, C = consulted, I = informed.

## 9. Definition of Done (per change)

- [ ] Tests at unit + integration layers, coverage on changed nodes
- [ ] Offline eval shows no quality regression (or documented trade)
- [ ] Load test at target QPS passes SLO
- [ ] Dashboards + alerts updated if telemetry changed
- [ ] Runbook updated if new failure mode
- [ ] Canary plan written; rollback rehearsed
- [ ] FinOps cost note attached (no surprise on $/1M)
- [ ] Owner + on-call rotation acknowledged

## 10. Retirement & deprecation

- Deprecation note 90 d before removal; migration path documented.
- Successor must be live and equal-or-better on quality + cost for ≥ 30 d.
- Telemetry kept 90 d post-removal for audit.

---
*Last updated: 2026-05-21. Owners: Ranking Platform PM with Ads ML lead, Infra lead, FinOps partner.*
