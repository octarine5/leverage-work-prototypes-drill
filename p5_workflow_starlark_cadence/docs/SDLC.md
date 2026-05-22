# SDLC — p5-workflow-starlark-cadence

## Branching model
- `main` — protected, always green, always deployable. Worker tags cut here.
- `feat/<topic>` — short-lived (< 1 week); rebase on `main` before review.
- `fix/<ticket>` — same lifecycle; mandatory regression test, ideally one
  that exercises the replay-determinism gate.
- `release/<vX.Y>` — cut from `main` for hardening; only fixes and version
  bumps land here; merged back to `main` on tag.

Trunk-based with feature flags for partially-shipped builtins (e.g. a new
`http.do` codepath ships dark behind `STARLARK_BUILTIN_V2=true`, promoted
after a week of replay-determinism soak in stage).

## CI/CD pipeline

| Stage | Job | Gate |
|---|---|---|
| 1. Pre-commit | gofmt, govet, ruff (for shim) | block on red |
| 2. Unit tests | `go test ./...`, pytest, < 60 s | block on red |
| 3. **Replay-determinism gate** | run every checked-in `.star` workflow twice; assert history identical | block on red |
| 4. Boot smoke | `uvicorn app:app` + `curl /health` | block on non-200 |
| 5. Load gate | locust 30 s @ 20 users on `/workflow/*`; p99 < SLO, errors < budget | block on red |
| 6. Container build | multi-arch image (Go worker + Python shim), SBOM | warn-only |
| 7. Stage deploy | helm upgrade to `stage` namespace | manual approve to prod |
| 8. Prod deploy | canary 5% → 25% → 100% on `workflow_replay_drift_total == 0` and start p99 healthy | auto-rollback on SLO burn |

The replay-determinism gate (stage 3) is the load-bearing gate for this
service: every Starlark workflow checked into the monorepo gets executed
twice by CI, and the two histories must be byte-identical. A property test
also fuzz-injects worker crashes mid-execution and re-runs to assert the
resumed history matches the original.

## Release process
1. Bump version in `go.mod` tag and `pyproject.toml`; PR labeled `release`.
2. Merge triggers tag `vX.Y.Z`, container build, and helm chart publish.
3. Canary 5% in prod for 1 hour with `workflow_replay_drift_total` rate == 0
   and workflow start p99 < 200 ms as gates.
4. Promote to 25% for 1 hour, then 100%.
5. Auto-rollback on SLO burn (PagerDuty-integrated).

## Runbook

### Symptom: replay drift detected (`workflow_replay_drift_total > 0`)
1. Identify the offending workflow def: query `workflow_replay_drift_total`
   by `reason` label. Common reasons: `event_type_mismatch`, `key_mismatch`,
   `cursor_overrun`.
2. Pull the workflow's history via `GET /workflow/{wid}` and diff the two
   runs in the postmortem.
3. Most common root cause: a workflow author called a non-deterministic
   builtin (e.g. `time.now()` instead of recorded `uuid()`). Audit the
   `.star` source for forbidden imports.
4. Mitigation: revert the offending bundle; freeze new submits of that def
   until the author lands a fix; add a lint rule to the bundler.

### Symptom: workflow start p99 burning
1. Check `/metrics` for `http_request_duration_seconds{path="/workflow/start"}`.
2. If high, suspect (a) bundle unpack on hot path (move to background pre-warm),
   (b) interpreter cold start (worker pool too small — scale replicas).
3. Look at `workflows_running` gauge — if growing unbounded, downstream worker
   pool is starved; scale Go worker fleet.

### Symptom: history store unavailable
1. The history store is the system of record. Writes failing means we cannot
   safely start new workflows OR resume crashed ones.
2. Action: flip `WORKFLOW_ACCEPT_NEW=false` (returns 503 from `/workflow/start`).
3. Existing running workflows in the worker pool will park until the store
   recovers — they cannot make forward progress without history writes.
4. After store recovery: flip flag back, watch `workflow_starts_total` rate
   return to baseline.

### Symptom: worker crash mid-execution
1. This is the happy path for the design. The task-queue resubmits the
   workflow to a healthy worker, which replays from history.
2. Verify: pick the affected workflow_id from the worker crash log; query
   `GET /workflow/{wid}`; confirm a new `started` event was not appended
   (replay should reuse the existing history cursor).
3. If a new `started` event WAS appended, the worker is misconfigured —
   it ran a fresh execution instead of replay. File an incident.

### Symptom: sandbox escape (Starlark CVE)
1. Quarantine: set `STARLARK_REJECT_NEW_BUNDLES=true`, returns 503 on submit.
2. Upgrade `go.starlark.net` to the patched version; rebuild and ship.
3. Audit recent bundle submissions against the CVE's exploit pattern (the
   security team will provide signatures).
4. Re-enable submits after the patched workers reach 100% rollout.
