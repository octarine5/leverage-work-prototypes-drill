# SDLC.md - p13-ads-pacing-twitter

## Branching

- `main` - always deployable. Protected; requires 1 review + green CI.
- `feature/<ticket>-<slug>` - dev branches. Squash-merge into `main`.
- `release/<yyyy.mm>` - cut from `main` monthly. Bugfixes cherry-picked back.
- `hotfix/<slug>` - cut from latest release tag for prod-only fixes
  (overflow incidents are the common trigger).

## CI / CD

Pipeline runs on every PR and on every push to `main`.

1. **Lint + type-check** - ruff + pyright on `app.py`, `main.py`,
   `monitoring/`.
2. **Unit tests** - pytest. Must cover the shard hash, the `spent + cost >
   budget` guard, and the `compute_pacing_params` throttle math from
   `main.py`.
3. **Smoke** - boot uvicorn, hit `/health`, `/ready`, `/status`, seed one
   campaign, fire one impression, assert spent == cost.
4. **Load gate** - locust headless (20 users, 30s) against a Docker
   container. Fail if p99 > 1ms on `/pacing/*` or error_rate > 0.01%.
5. **Overflow regression gate** - replay a recorded day of impressions (1k
   campaigns, ~1M impressions) and assert the per-campaign overflow rate
   stays under 0.1%. **PR fails if overflow rate doubles vs `main`.** This
   is the hard correctness gate.
6. **Container build** - tag with `git sha`. Push to internal registry.
7. **Staging deploy** - kustomize apply to `ads-pacing-staging`. Mirror 1%
   of prod impression traffic for 5 min; compare overflow + accuracy vs
   prod baseline.
8. **Prod deploy** - manual approval. Canary one shard at a time
   (24 stages), with auto-rollback if `pacing_overflow_dollars` or p99
   regresses (Argo Rollouts). Full rollout takes ~2h, intentionally slow.

## Release

- Cadence: weekly minor (`v2026.05.x`). Pacing-algorithm changes (touching
  `compute_pacing_params`) are gated behind a feature flag and shadow-eval
  for a full 24h before flipping.
- Cut a Git tag, draft notes in `docs/CHANGELOG.md`, post to #ads-pacing.

## Runbook (oncall)

### Alert: overflow spike (`pacing_overflow_dollars_sum` rate > $100/min)
1. Confirm with Grafana: is it one campaign, one shard, or fleet-wide?
2. One campaign -> hit `POST /v1/pacing/{id}/override` with `rate=0`,
   `ttl_s=600`. Ping advertiser support.
3. One shard -> check `pacing_shard_leader{shard=...}` - if 0, the leader
   died and reads are stale. Manually pin a new leader (see ZK runbook
   below).
4. Fleet-wide -> roll back the latest pacing-algorithm flag. This is the
   "smart pacing went dumb" failure mode.

### Alert: shard leader loss (`pacing_shard_leader{shard="X"}` = 0 for >60s)
1. Confirm ZK session: `zkCli.sh -server zk1:2181 ls /pacing/leaders`.
2. If ZK is healthy but no replica claimed leadership, manually pin via
   the override API: `POST /v1/shards/{shard_id}/leader` with the desired
   replica. The hardcoded "shard 0 leader" in `app.py` is the placeholder
   for what will be a real ZK ephemeral node in M1.
3. If ZK is unhealthy, page the storage team. Pacing serves stale params
   for up to 5 min; degradation is graceful, no need to drop traffic.

### Alert: read p99 > 5ms on `/pacing/*`
1. Check uvicorn worker CPU - most often a GIL-bound serialization bug
   after an experiment-storage change.
2. If `pacing_decisions_total{outcome="unknown"}` is climbing, a campaign
   sync is broken - check the budget-seeder CronJob.
3. Worst case: flip `featureflag pacing.passthrough=true` to bypass and
   serve every impression (overflow becomes possible) while you debug.

## Observability hooks

All metrics emitted by `monitoring/observability.py`. Dashboards live in
`monitoring/grafana/`. Tracing exports to OTLP if `OTEL_EXPORTER_OTLP_ENDPOINT`
is set in the pod env. Hot signals:

- `pacing_decisions_total{outcome}` - traffic split by served / exhausted /
  unknown.
- `pacing_overflow_dollars` - $ over-spent per campaign per event.
- `pacing_shard_leader{shard}` - 1/0 per shard; sum across replicas should
  equal 24.
- `http_request_duration_seconds{path="/pacing/{campaign_id}"}` - the hot
  read p99.
