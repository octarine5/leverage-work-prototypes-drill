# Temporal Cloud Operations (Durable Deployments) — Proposal

> One-pager that answers: who needs this, how big is the prize, what infra leverage does the design unlock.

## 1. Business use case

**Problem.** Transient cloud failures (rate limits, intermittent 5xx, IAM eventual consistency, brief partition events) cause ~4% of deployments to fail mid-flight in our existing Spinnaker-style orchestrator. Each failure costs an on-call and a manual restart, and lost progress means the deployment starts from step 0 — sometimes worse, with partially applied side effects. Durable execution (Temporal-style) checkpoints progress so transient failures become invisible retries.

**Primary users / consumers.** Deploy automation, capacity ops, cost-ops automation, infra remediation pipelines. Operators are the deploy platform team.

**Existing alternatives.** Spinnaker-with-retries (current; ~4% failure), bash + retries (worse), Argo Workflows (k8s-coupled), homegrown state machine (effort-heavy and brittle).

**Success criteria (12-month).** Transient-failure-induced deploy failure rate < 0.001% (matching Netflix's reported 4% → 0.0001%); workflow durability 100% across worker restarts; recovery time after crash < 10 s; zero unnecessary child workflow fan-out (cost guard).

## 2. Opportunity sizing

| Layer | Definition | Value | Source / Assumption |
|---|---|---|---|
| **TAM** | Cloud workflow / orchestration infra | $8B | Forrester 2026 orchestration forecast |
| **SAM** | Internal deploy/orchestration substrates | $1.8B | Large engineering orgs |
| **SOM** | 3-year capture | $28M | Internal platform consolidation |
| **Internal value** | On-call toil + deploy success | $12M/yr | 8 FTE on-call reduction + revenue protected by faster deploys |

**Demand signal.** Deploy platform incident reports show ~60% of deploy on-call pages traceable to transient failures; cost-ops automation team has signed on.

## 3. Infra performance boost (quantified)

Baseline = best-effort sequencing with naive retries; crashes erase progress.

| Metric | Baseline | Target (this service) | Δ | How |
|---|---|---|---|---|
| Transient-failure deploy failure rate | ~4% | <0.001% | -99.97% | Durable history; retry from last checkpoint |
| Workflow durability | none | 100% | + | Persisted event log |
| Recovery time after crash | manual (minutes-hours) | < 10 s | -99% | Replay from history |
| Deploy throughput | 1.0x | 1.2x | +20% | Less retry-from-zero waste |
| Child workflow fan-out cost | unbounded | bounded | + | Avoid unnecessary child workflows |
| Availability of orchestration plane | 99.9% | 99.95% | + | Stateless worker + durable history |

**Why these numbers are achievable.**
- Durable execution that checkpoints step-by-step turns a transient failure into a transparent retry from the same step, not the start.
- Replaying from history is bounded by history size, which is small for typical deployment workflows.
- The Netflix-reported 4% → 0.0001% is the empirical anchor.

## 4. Risk & non-goals

- **Non-goals.** Not a deploy DSL (we orchestrate existing steps); not multi-cloud abstraction in v1.
- **Top risks.** History store sizing; replay cost on long workflows; over-using child workflows (cost trap).
- **Migration cost.** ~3 weeks per workflow author to convert step graph to Temporal workflow.

## 5. Decision asks

- [ ] Headcount: 3 eng for 6 months (Temporal cluster, SDK, devexp).
- [ ] Budget: $400k for Temporal cluster + history storage.
- [ ] Cross-team dependency from: deploy platform, cost-ops, infra remediation owners.

---
*Last updated: 2026-05-21. Owner: Deploy Platform / Durable Orchestration.*
