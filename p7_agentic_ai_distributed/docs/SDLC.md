# SDLC.md — p7 Agentic AI Distributed

Engineering lifecycle for the durable MCP tool gateway. Owner: Agent Platform.

## 1. Branching model

Trunk-based with short-lived feature branches.

```
main  ─────●──────●──────●──────●──────●────►   (always releasable)
            \      \      \      \
             f1     f2     f3     hotfix-*
```

| Branch | Lifetime | Merge gate |
|---|---|---|
| `main` | permanent | green CI + 1 review + tool-call SLO pass |
| `feature/<slug>` | ≤ 3 days | rebase before merge; squash on merge |
| `hotfix/<incident>` | hours | fast-track via on-call review; backport to release tag |

Rules:
- No long-lived branches; if a feature can't land behind a flag in 3 days,
  break it down.
- Temporal workflow code (`workflows.py`, `activities.py`) ships dark behind
  `TOOL_BACKEND=stub|temporal` env, default `stub` until staging perf gate passes.
- Workflow versioning uses `patched()` markers — never edit a deployed
  workflow's logic without a version branch.

## 2. CI/CD pipeline

```
┌─ lint ─┐   ┌─ unit ─┐   ┌─ integration ─┐   ┌─ perf gate ─┐   ┌─ image ─┐   ┌─ deploy ─┐
│ ruff   │ → │ pytest │ → │ Temporal      │ → │ p99 < 200ms │ → │ docker  │ → │ argocd   │
│ mypy   │   │ cov≥80 │   │ dev server    │   │ success>99.5│   │ buildx  │   │  staging │
└────────┘   └────────┘   │ workflow e2e  │   └─────────────┘   └─────────┘   └──────────┘
                          └───────────────┘
```

- **lint**: ruff + mypy strict on `workflows.py` (determinism rules).
- **unit**: pytest; mocks for activities; replay tests for every workflow
  using `Replayer` against recorded histories.
- **integration**: spins up `temporal server start-dev` in CI; runs the worker
  and benchmark harness against it.
- **perf gate**: Locust 30s soak; blocks merge on p99 regression > 15% vs
  `main` baseline stored in `/tmp/p7_perf_baseline.csv`.
- **deploy**: ArgoCD progressive rollout (10% → 50% → 100%) with auto-rollback
  on `http_requests_total{status=~"5.."}` rate > 0.5%.

## 3. Release & runbook

- Tag `vX.Y.Z` on green main; image pushed to internal registry.
- **Runbook entries**:
  - *Workflow stuck in pending*: check worker liveness; `temporal workflow
    terminate` if poisoned.
  - *Retry amplification spike*: inspect upstream tool health; consider
    circuit-breaker flip via `/admin/tools/{name}/disable`.
  - *Temporal history bloat*: confirm `maximum_attempts` cap is finite for
    non-critical tools; default 10.

## 4. Testing matrix

| Layer | Tool | Frequency |
|---|---|---|
| Unit | pytest + temporalio test harness | every PR |
| Replay | `Replayer` over `recordings/*.json` | every PR (catches non-determinism) |
| Load | Locust against staging | nightly + pre-release |
| Chaos | kill -9 worker mid-workflow | weekly |
