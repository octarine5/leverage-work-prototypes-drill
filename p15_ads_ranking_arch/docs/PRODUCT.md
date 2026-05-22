# PRODUCT.md — Multi-Stage Ads Ranking DAG

> Companion to `PROPOSAL.md` and `DESIGN.md`. Product framing through the lens of three customer personas: the ads ranking ML engineer (primary), the infra team (operator), and FinOps (cost owner).

## 1. Who this is for

| Persona | Daily job | Today's pain | What they want from this platform |
|---|---|---|---|
| **Ads ranking ML eng** (primary) | Ship/tune retrievers, scorers, diversity for an ads surface | "Hero Retriever" hides blind spots; experimenting with a new candidate source = 4-week refactor of a monolith; cold-start users get garbage; offline AUC ≠ online lift | A versioned DAG where retrievers/scorers/filters are pluggable nodes; safe canary per surface; fast A/B turnaround on blend weights |
| **Infra team** (operator) | Keep p99 < 200 ms at 50k QPS; manage rollouts, alerts, on-call | One pipeline per team to operate; no shared SLOs; bespoke wiring; surprise blow-ups when a retriever degrades | A single DAG runtime with uniform SLOs, per-stage tracing, breaker on a degraded branch, capacity model that scales |
| **FinOps** (cost owner) | Drive $/1M rankings down; justify GPU spend; budget retrieval+scoring fleets | Heavy scoring runs on ineligible candidates; can't attribute $ to a stage; no per-surface chargeback | Per-stage cost telemetry; `candidates_scored` as a primary cost SLI; chargeback by surface×DAG-version |

## 2. The job-to-be-done (JTBD)

> *"When I — an ads ranking ML eng — want to ship a better ranking for my surface, give me a DAG where I can plug retrievers, set k-caps, tune diversity, and run a safe canary in days not weeks, while infra and FinOps know exactly what it costs and where it spends latency."*

The three personas share one DAG abstraction; each gets a tailored slice:

- **ML eng** sees: DAG spec YAML, blend weights, k-caps, offline AUC, online lift dashboards.
- **Infra** sees: per-stage p50/p99, branch error rates, breaker state, capacity headroom.
- **FinOps** sees: `candidates_scored`, $/1M rankings per surface, score-stage GPU hours.

## 3. Top user stories (prioritized)

### P0 — must ship v1
1. **(ML eng)** As an ads ranker, I add a new CF retriever node to my surface's DAG via spec change, and canary it against the production DAG with auto-rollback on AUC regression.
2. **(ML eng)** As an ads ranker, I cap heavy-scoring candidate count to 1.5k for my surface, and the platform enforces it across all DAG versions.
3. **(Infra)** As an SRE, when a retrieval branch errors > 1% for 2 min, the DAG continues with remaining branches and pages me with the offending node.
4. **(FinOps)** As FinOps, I see weekly $/1M rankings per surface and per DAG version, so I can attribute spend to changes.

### P1 — fast-follow
5. **(ML eng)** I A/B-test ensemble blend weights without redeploy, via runtime config flip.
6. **(Infra)** I cap retrieval fan-out so a runaway DAG can't take down upstream candidate stores.
7. **(FinOps)** I get an alert when `candidates_scored` exceeds the baseline by 2x — early signal of cost regression.

### P2 — later
8. **(ML eng)** Learned blend weights (vs. manual) per surface.
9. **(Infra)** Cross-region DAG state for failover.
10. **(FinOps)** Per-tenant chargeback with budget guardrails.

## 4. Surface expectations (what changes for each persona)

| Persona | Before this platform | After v1 |
|---|---|---|
| ML eng | 4-wk retriever swap; no canary; offline-only eval | YAML spec swap; canary in days; offline+online eval wired |
| Infra | 3 bespoke ranking pipelines; no shared SLO | 1 DAG runtime; uniform p99/error SLOs; per-stage tracing |
| FinOps | $30 / 1M (estimate); no attribution | $12 / 1M target; per-stage attribution; surface-level chargeback |

## 5. Non-goals (v1)

- Not building the underlying retrievers — we orchestrate them.
- No online-learning loop (offline eval only in v1).
- No per-surface UX layout — that stays with surface teams.
- No multi-tenant strict isolation (cluster-level isolation only).

## 6. Success metrics (north stars)

| Metric | Owner | Target (12 mo) | Source |
|---|---|---|---|
| Ranking p99 | Infra | < 200 ms | `ranking_seconds{quantile=0.99}` |
| Offline AUC | ML eng | ≥ 0.85 | weekly eval |
| `candidates_scored` mean | ML eng + FinOps | < 2k | counter / requests |
| $/1M rankings | FinOps | < $12 | compute$ / rankings |
| Surfaces on shared DAG | Platform PM | 3 (ads, search, recs) | deployment registry |
| Time-to-ship new retriever | ML eng | < 1 wk | retro tracking |

## 7. Risks the product team owns

- **Per-surface blend tuning sprawl** → mitigation: starter blend weights + per-surface override registry.
- **DAG abstraction leaks** (a surface wants something the DAG can't express) → mitigation: escape-hatch custom node type with stricter review.
- **Cost attribution disputes** → mitigation: FinOps signs off on attribution model before v1 ships.

---
*Last updated: 2026-05-21. Owners: Ranking Platform PM, Ads ML lead, Infra lead, FinOps partner.*
