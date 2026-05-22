# SDLC — p2-stream-data-freshness

## Branching model
- `main` — protected, always green, always deployable. Tags cut here.
- `feat/<topic>` — short-lived (< 1 week); rebase on `main` before review.
- `fix/<ticket>` — same lifecycle as `feat/`; mandatory regression test.
- `release/<vX.Y>` — cut from `main` for hardening; only fixes and version
  bumps land here; merged back to `main` on tag.

Trunk-based with feature flags. Compaction strategy switch (`record` vs
`rowgroup`) is the canonical feature-flag example: shipped dark behind
`COMPACTION_MODE=rowgroup`, promoted dataset-by-dataset after observing the
compaction-work-units delta in stage.

## CI/CD pipeline

| Stage | Job | Gate |
|---|---|---|
| 1. Pre-commit | ruff, black, mypy | block on red |
| 2. Unit tests | pytest, < 60 s | block on red |
| 3. **Freshness-correctness gate** | property tests: dedup latest-wins, compaction is idempotent, checkpoint-id monotonicity | block on red |
| 4. Boot smoke | `uvicorn app:app` + `curl /health` | block on non-200 |
| 5. Load gate | locust 30 s @ 20 users; p99 < SLO, errors < budget | block on red |
| 6. Container build | multi-arch image, SBOM | warn-only |
| 7. Stage deploy | helm upgrade to `stage` namespace | manual approve to prod |
| 8. Prod deploy | per-dataset canary; freshness-lag healthy | auto-rollback on SLO burn |

The freshness-correctness gate (stage 3) uses `hypothesis` to generate event
streams with random key reorderings, replays, and partial compactions, and
asserts: (a) post-compaction state is a function of the latest event per key,
regardless of arrival order; (b) running `/compact` twice in a row is a no-op
on the second call (idempotency); (c) the `data_freshness_seconds` histogram
observation never decreases past zero (no negative lag artifacts).

## Release process
1. Bump version in `pyproject.toml`; PR labeled `release`.
2. Merge triggers tag `vX.Y.Z`, container build, and helm chart publish.
3. Per-dataset canary: enable `rowgroup` compaction on one low-traffic dataset
   for 1 hour, watch `compaction_work_units` and `data_freshness_seconds` p99.
4. Promote dataset-by-dataset, biggest-traffic datasets last.
5. Auto-rollback on freshness SLO burn or compaction-failure spike.

## Runbook

### Symptom: freshness lag > 5 min
1. Hit `/freshness` and `/status` — confirm queue depth is non-trivial.
2. Check `partition_lag_events{partition}` — if skewed, suspect a producer
   hot-key; coordinate with the producer team to rebalance.
3. If queue depth is climbing without skew, scale Flink task managers
   (HPA on `data_freshness_seconds`, not CPU).
4. As a last resort, trigger `/compact` to reclaim memory and force the
   row-group merge; this is safe but does not fix the source.

### Symptom: compaction wall-time exceeds checkpoint interval
1. Read `compaction_runs_total` and `compaction_files_collapsed` — confirm
   that small-file count is the driver, not work units per file.
2. If the count is large and persistent, raise the compaction trigger
   threshold and shorten the checkpoint interval so commits land more often.
3. Confirm `COMPACTION_MODE=rowgroup`; if a dataset is still on `record`
   mode, that's the regression — flip the flag.

### Symptom: skip/dup events after failover
1. Read the latest two entries from `commits.audit` — confirm both carry a
   non-null `checkpoint_id`. A null means the commit was written without
   coordinator alignment (a known v0 bug).
2. Replay from the highest `checkpoint_id` whose commit successfully landed
   in the sink. The dedup pass on compaction absorbs duplicates by key.
3. File a ticket if any commit has a null `checkpoint_id` in current code —
   that path should be unreachable post-v1.0.

## Observability ownership
- **Metrics**: shipped by `monitoring/observability.py`; on-call owns the
  Grafana dashboard, infra eng owns the metric contract.
- **Tracing**: OTLP exporter is no-op unless `OTEL_EXPORTER_OTLP_ENDPOINT` is
  set in the environment — local dev stays cheap, prod traces flow to the
  shared collector.
- **Alerts**: freshness-lag burn rate (multi-window, multi-burn), compaction
  failure rate, commit success rate. Defined in the platform alert repo,
  not here.
