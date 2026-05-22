# Temporal Cloud Operations — SDLC

Operational lifecycle for the durable deployment runner: how code, schema, and
workflow definitions move from author laptop to production, and how we keep the
plane healthy in the steady state. Pairs with `PROPOSAL.md`, `PRODUCT.md`,
`DESIGN.md`.

## 1. Environments

| Env | Purpose | Backing store | Traffic source |
|---|---|---|---|
| `dev` | Author iteration, unit + replay tests | In-memory dict (`_deploys`) | Local curl / pytest |
| `staging` | Integration + chaos + perf | Single-node history store + Prom | Locust + chaos injector |
| `prod` | Real deploys | Replicated history + Prom + alerts | Deploy CLI, release manager UI |

## 2. Branching + review

- Trunk-based, short-lived branches.
- All workflow edits require a **replay-compat test**: replay the last
  N completed prod workflows against the new code; any divergence blocks merge.
- Activity (step) signature change → versioned activity name; deprecation
  window is one release train.
- Reviewers: 1 platform engineer + 1 person from the highest-traffic caller
  (usually release management).

## 3. CI pipeline

| Stage | Gate | Failure action |
|---|---|---|
| lint / typecheck | mypy, ruff | block |
| unit tests | pytest, fast | block |
| workflow replay test | replay 1k recent prod histories | block |
| perf smoke | locust 30s @ 20 vu vs `app.py` | warn if p95 > 250 ms |
| chaos smoke | inject 10% transient + 1% crash | block if recovery > 30 s |
| container build | OCI image | block |
| security scan | dep + image CVE | block on high |

## 4. Release flow

1. **Canary plane.** New worker version receives 1% of new workflows; live
   workflows continue on their pinned version.
2. **SLO watch (30 min).** Transient-failure deploy failure rate, recovery
   time, history size p99.
3. **Ramp 1% → 10% → 50% → 100%** if SLOs green; auto-rollback otherwise.
4. **Drain old workers** only after all workflows pinned to old version
   complete (durable: we wait for the history, not a timer).

## 5. Schema + history evolution

- Event schema is **additive** within a major version. New fields are
  optional and ignored by old replayers.
- Major schema bump = new workflow major version; old workflows complete on
  old code path.
- History store migrations are dual-write + read-shadow for at least one
  release.

## 6. Observability surface (operational contract)

| Signal | Endpoint / channel | Used by |
|---|---|---|
| Liveness | `GET /health` | k8s, deploy CLI |
| Readiness | `GET /ready` | LB, k8s |
| Metrics | `GET /metrics` | Prometheus → Grafana → PagerDuty |
| Workflow state | `GET /deploy/{id}` | Mei, Diego |
| Aggregate | `GET /status` | release dashboard |

Alert routing:
- Page Ravi: recovery time > 30 s, plane availability < 99.9%.
- Slack release team: any restart-from-zero (durability violation).
- Email cost-ops: child-workflow fan-out > 2x baseline.

## 7. Incident playbook (top-3)

1. **Transient failure rate spike.** Check cloud provider status; if external,
   widen retry backoff; if internal, freeze deploys.
2. **Worker crash loop.** Replay history for affected workflow_ids on a
   quarantined worker; if replay diverges, roll back worker version.
3. **History store hot partition.** Rebalance partition key; if a single
   workflow_id is hot, investigate signal/cancel storm from caller.

## 8. Capacity + cost

- Worker pool sized to deploys/hour SLO (≥ 5000) with 2x headroom.
- History storage budget: 100 KB p99 per workflow × deploys-retained-90d.
- Cost guardrail: child workflows audited weekly; > 2x baseline opens a ticket.

## 9. Deprecation

- Deprecate an activity by registering the new version, dual-writing for one
  release, then removing the old.
- Deprecate a workflow by stopping new starts, then waiting for all live
  workflows to complete (no force-kill).

---
*Last updated: 2026-05-21. Owner: Deploy Platform / Durable Orchestration.*
