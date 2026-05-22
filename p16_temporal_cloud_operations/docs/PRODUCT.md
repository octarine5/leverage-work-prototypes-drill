# Temporal Cloud Operations — Product Doc

Companion to `PROPOSAL.md` (why) and `DESIGN.md` (how). This doc covers
**who uses it, what jobs they're hiring it for, what success looks like for them,
and what we will not build**. Anchored to the Netflix-reported reliability lift
(transient deployment failures ~4% → ~0.0001%) achieved by durable execution.

## 1. Personas

### Persona A — Platform / SRE Engineer ("Ravi")
- **Role.** Owns the deploy substrate, on-call for deploy-plane incidents.
- **Pain today.** ~4% of deploys fail mid-flight from transient cloud errors.
  Each failure pages a human; restart loses progress; partial side effects
  require manual cleanup.
- **Job-to-be-done.** "When a transient cloud failure hits a deploy, I want
  the workflow to resume from the last checkpoint so my pager stays quiet."
- **Success signal.** Pages from transient-failure deploys drop > 99%.

### Persona B — Release Manager ("Mei")
- **Role.** Coordinates multi-service releases across regions.
- **Pain today.** "Deploy failed at step 7 of 12" forces re-running the whole
  release; release windows blow.
- **Job-to-be-done.** "Give me a deploy that either completes or resumes
  exactly where it stopped — without me knowing or caring why it paused."
- **Success signal.** Release-window adherence > 99%; zero manual restart-from-zero.

### Persona C — App Team Engineer ("Diego")
- **Role.** Owns one service; calls the deploy API a few times per week.
- **Pain today.** Flaky deploys feel random; rollbacks are scary because
  state from the failed attempt isn't observable.
- **Job-to-be-done.** "Submit a deploy and get a stable `deploy_id` whose
  history I can inspect; rollbacks should be a workflow signal, not a prayer."
- **Success signal.** Deploy success rate > 99.99% for app teams; clear history
  endpoint exposes step-level state.

## 2. Jobs-to-be-Done → Surface mapping

| JTBD | Persona | Surface | KPI |
|---|---|---|---|
| Submit durable deployment | Diego | `POST /deploy` | deploy_id returned, retries observable |
| Inspect deploy state | Mei, Diego | `GET /deploy/{id}` | step-level state visible |
| Operate the deploy plane | Ravi | `/metrics`, `/health`, `/ready` | SLO dashboards green |
| Audit release campaign | Mei | `GET /status` (aggregate) | completion ratio per release |
| Resume after worker crash | Ravi | replay from history (internal) | recovery < 10 s |

## 3. Product principles

1. **Durability is the default, not a flag.** Every deploy is a workflow with a
   persisted history; there is no "fast path" that skips checkpointing.
2. **Transient failures are invisible.** Users see at most a retries counter;
   they never see a transient-failure-induced deploy failure.
3. **State is queryable, not buried in logs.** `GET /deploy/{id}` is the
   source of truth, not a Slack thread.
4. **Bounded fan-out.** Child workflows are an explicit decision, not the
   default — the cost trap from over-fan-out is a watched SLO.
5. **Operator ergonomics beat workflow author ergonomics when they conflict.**
   On-call sleep > novel DSL features.

## 4. Out of scope (v1)

- Deploy DSL / no-code workflow authoring. We orchestrate steps; we do not
  redesign how steps are written.
- Multi-cloud abstraction. v1 is single-substrate.
- Cost-aware scheduling. Future work; SLO panel watches cost but does not act.
- General-purpose workflow engine for non-deploy use cases. Possible later.

## 5. Release plan (rough)

| Wave | Scope | Persona unlocked |
|---|---|---|
| M0 (this prototype) | FastAPI shim + observability + perf harness | Ravi (prove plane) |
| M1 | Persisted history (JSONL → KV) + replay-on-crash | Ravi, Mei |
| M2 | Step-level retry policy + signals/cancels | Mei, Diego |
| M3 | Bounded child workflows + audit | Mei |
| M4 | Multi-region failover of orchestration plane | Ravi |

## 6. What we measure (product KPIs vs engineering SLOs)

| Layer | Metric | Owner |
|---|---|---|
| Product | Deploy success rate seen by app team | Diego |
| Product | Release-window adherence | Mei |
| Product | On-call pages per 1k deploys | Ravi |
| Engineering | Transient failure injection rate (test harness) | Platform |
| Engineering | History size per workflow p99 | Platform |
| Engineering | Recovery time after crash | Platform |

---
*Last updated: 2026-05-21. Owner: Deploy Platform / Durable Orchestration.*
