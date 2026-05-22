# PRODUCT — p5-workflow-starlark-cadence

## One-liner
A Starlark-on-Go workflow runner with Cadence-style record-and-replay history
that lets engineers express loops, conditionals, and composition in a sandboxed
Python-subset while guaranteeing deterministic resume after crash — without
the onboarding cost of native Temporal/Cadence SDKs.

## Personas

### Workflow Platform / Infra Engineer (primary)
- **Owns**: the worker fleet, the Starlark interpreter integration, the history
  store schema, the bundle format, the replay-determinism test suite.
- **Pain today**: the in-house JSON/YAML DSL is at its expressiveness ceiling
  (no loops, no conditions, no composition); Cadence in native Go has a steep
  onboarding cliff for app teams; replay drift from non-deterministic builtins
  silently corrupts retries.
- **Wins with p5**: small builtin surface (`sleep`, `uuid`, `http.do`) where
  every side effect is recorded; replay cursor enforces determinism; `.tar.gz`
  bundles give one immutable artifact per workflow version.

### Application Developer (workflow author)
- **Owns**: the business logic of individual workflows — deploy pipelines,
  cost-ops automation, data backfills, cross-system orchestration.
- **Pain today**: rewriting branching logic by chaining DSL steps; debugging
  a JSON DSL feels like writing assembly; no clean way to compose helpers.
- **Wins with p5**: real `if/for/def` in Starlark; helpers ship inside the
  tarball next to `workflow.star`; the runner sandbox is opinionated, so a
  workflow that compiles is mostly a workflow that will replay.

### SRE / On-call
- **Owns**: pager, runbook, capacity, the worker pool health dashboard.
- **Pain today**: a partial workflow execution after a worker crash is
  ambiguous — did the HTTP call go out or not? Manual reconciliation per
  incident.
- **Wins with p5**: history is the source of truth — replay is automatic on
  resume; `/workflow/{wid}` exposes the full event log for postmortem;
  `workflow_replay_drift_total` is a single SLI for "we just shipped a
  non-deterministic workflow."

## Features (in scope for the prototype)

1. **Workflow start** — `POST /workflow/start` accepts an inputs dict and the
   workflow def name, allocates a workflow id, records the `started` event,
   returns `{workflow_id, status:"running"}`. Increments `workflow_starts_total`.
2. **Step append** — `POST /workflow/{wid}/step` appends an arbitrary event to
   the history (timer fired, activity result, side-effect recorded, complete).
   Mirrors the Cadence event stream from the Go prototype; in production
   real workers would call this internally rather than over HTTP.
3. **History query** — `GET /workflow/{wid}` returns the full event log for
   replay, debugging, or audit.
4. **Status** — `GET /status` exposes total and running workflow counts —
   the on-call glance.
5. **Starlark + replay core** (in `main.go`) — sandboxed interpreter,
   record-on-first-run / read-on-replay builtins, tarball bundle loader,
   side-by-side benchmark vs the baseline JSON DSL.

## Non-goals

- **Not a Temporal replacement.** No child workflows in v1; no high-fan-out
  signal/query semantics; no cross-region failover.
- **No persistent history store in the shim.** The FastAPI service holds
  history in a process-local dict — fine for SLI/observability and the
  determinism test surface; production swaps in Cassandra/Postgres.
- **No cross-language SDK.** Starlark is the only authoring surface.
- **No live worker pool in the shim.** The Go binary in `main.go` is the
  worker; the Python service is the control plane and metrics surface.
- **No scheduler.** Workflows are started by API; cron-like scheduling is a
  v2 ADR.
