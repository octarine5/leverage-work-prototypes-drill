# SDLC — p1-pull-based-index

## Branching model
- `main` — protected, always green, always deployable. Tags cut here.
- `feat/<topic>` — short-lived (< 1 week); rebase on `main` before review.
- `fix/<ticket>` — same lifecycle as `feat/`; mandatory regression test.
- `release/<vX.Y>` — cut from `main` for hardening; only fixes and version
  bumps land here; merged back to `main` on tag.

No long-lived `develop` branch — trunk-based with feature flags for incomplete
work. The pause/resume control plane is the canonical example: shipped dark,
gated by `INGEST_PAUSE_ENABLED=true`, promoted after a week of soak.

## CI/CD pipeline

| Stage | Job | Gate |
|---|---|---|
| 1. Pre-commit | ruff, black, mypy | block on red |
| 2. Unit tests | pytest, < 60 s | block on red |
| 3. **Ingest-correctness gate** | property tests: idempotency, version monotonicity, batch ordering | block on red |
| 4. Boot smoke | `uvicorn app:app` + `curl /health` | block on non-200 |
| 5. Load gate | locust 30 s @ 20 users; p99 < SLO, errors < budget | block on red |
| 6. Container build | multi-arch image, SBOM | warn-only |
| 7. Stage deploy | helm upgrade to `stage` namespace | manual approve to prod |
| 8. Prod deploy | canary 5% → 25% → 100% on freshness-lag healthy | auto-rollback on SLO burn |

The ingest-correctness gate (stage 3) uses `hypothesis` to generate event
streams with random reorderings and replays, and asserts: (a) the index state
is a function of the highest-versioned event per `doc_id`, regardless of
arrival order; (b) `/ingest` and `/ingest/batch` yield identical end-state for
the same logical event set; (c) pause/resume never drops events.

## Release process
1. Bump version in `pyproject.toml`; PR labeled `release`.
2. Merge triggers tag `vX.Y.Z`, container build, and helm chart publish.
3. Canary 5% in prod for 1 hour with `freshness_lag_seconds` p99 < 2 s and
   `index_updates_failed_total` rate < 1/min as gates.
4. Promote to 25% for 1 hour, then 100%.
5. Auto-rollback on SLO burn (PagerDuty-integrated).

## Runbook

### Symptom: consumer lag growing
1. Check `kafka_consumer_lag_records{partition}` per partition. If lag is
   skewed to one partition, a producer hot-key is likely.
2. Check writer queue depth (`ingest_queue_depth`). If saturated, scale the
   writer pool (env `INGEST_WRITER_CONCURRENCY`).
3. If pool saturation is sustained, scale replicas (HPA on lag, not CPU).

### Symptom: Kafka rebalance storm
1. Identify the consumer group: `kafka-consumer-groups --describe --group p1-indexer`.
2. Check for slow `poll()` — look at `index_update_duration_seconds` p99. If
   > `max.poll.interval.ms / batch.size`, the consumer is missing heartbeats.
3. Mitigation: reduce `max.poll.records` (env `KAFKA_MAX_POLL_RECORDS`) and
   restart pods one-by-one.

### Symptom: dead-letter accumulation
1. DLQ topic: `p1-indexer-dlq`. Inspect with `kafka-console-consumer`.
2. Categorize: malformed schema vs. downstream write failure.
3. Malformed: file ticket against producer team; do not replay.
4. Write-failure: after underlying fix, run `scripts/replay_dlq.py --since
   <ts>` which re-publishes to the live topic with a `replayed=true` header.

### Symptom: corrupted index / need full rebuild
1. Pause writer: `POST /control/pause`.
2. Truncate the index store.
3. Reset consumer offset: `kafka-consumer-groups --reset-offsets --to-earliest
   --group p1-indexer --topic docs --execute`.
4. Resume: `POST /control/resume`. Watch `freshness_lag_seconds` drain.
5. Expected replay throughput: 3x steady-state; full rebuild ETA = retention /
   replay-rate.

### Symptom: pause stuck
- `/control/pause` writes a flag in process memory only (in this prototype).
  Production must persist to the consumer group's metadata so a pod restart
  doesn't silently resume. Open issue: `#TODO-pause-durability`.
