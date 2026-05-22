# PRODUCT.md - p13-ads-pacing-twitter

## Mission
Pace ad delivery so every campaign spends its daily budget smoothly across 24
hours without overshooting. Decouples request-time decisions from budget math
by publishing pacing parameters from a sharded leader every 10s and reading
them from a local cache on the ad-serving hot path.

## Personas

### Ads Platform Engineer ("Priya")
Owns the pacing service and its shard topology. Cares about correctness of the
24-way account hash, leader-election semantics, and the rollout story for
algorithm changes.
- Pain: pacing bugs are silent - a 3% overshoot only shows up at end-of-day
  reconciliation when advertisers complain.
- Win: `pacing_overflow_dollars` histogram alerts within 60s; per-shard leader
  gauge makes ZK split-brain visible on the dashboard.

### Advertiser ("Alex")
Spends $500-$50k/day across campaigns. Cares about even delivery, not blowing
through budget by lunchtime, and not under-delivering at end of day.
- Pain: "front-loaded" campaigns burn budget in the first 2h and go dark.
- Win: ±2% accuracy SLO on daily-budget delivery; manual override API for
  promotional moments (e.g. Super Bowl) without page-ops.

### SRE ("Sam")
On-call for the pacing tier. Cares about p99 read latency, leader uptime,
graceful degradation when ZK is flaky.
- Pain: pacing reads block ad-serving - 1ms of extra latency cascades to ad
  fill rate and revenue.
- Win: decisions read from a local cache (sub-ms p99), shard leader loss
  triggers a documented failover runbook with manual override as the escape
  hatch.

## Features

### Now (prototype)
- `POST /campaign/budget` - seed a campaign's daily budget; routes by hash.
- `POST /impression` - record a charged impression; rejects if budget is
  exhausted.
- `GET  /pacing/{id}` - read the current per-campaign pacing state.
- `GET  /status` - shard count + total campaigns, for warm-up probes.
- `GET  /health`, `/ready`, `/metrics` - via `monitoring/observability.py`.

### Next (Wave-4)
- Real time-based pacing (computed every 10s from budget + live spend) -
  replace the simple `spent > budget` guard with a proper throttle.
- ZooKeeper leader election per shard (today: shard 0 is hardcoded leader).
- Redis-backed publish/subscribe of pacing params so the FastAPI process
  doesn't hold the source of truth in memory.
- Experiment-traffic packing (one Redis key per campaign holds all
  experiments) - the 60%+ read-reduction lever from the blog post.

### Later
- Multi-region: replicate pacing params cross-region with conflict resolution
  on the budget counter.
- Per-advertiser quotas + chargeback on overflow.
- Predictive pacing (ML on intra-day spend curves) for "smart pacing" mode.

## Roadmap to production pacing

1. **M0 - today.** FastAPI shim with in-memory 24 shards + hardcoded leader.
   Validates API contract, observability hooks, load-test harness.
2. **M1 - 4 weeks.** Add ZK leader election; replace memory with Redis.
   Target: ±2% accuracy on a 1k-campaign synthetic day, < 0.1% overflow.
3. **M2 - 8 weeks.** Time-based recompute loop (10s tick) + experiment
   storage packing. Target: 60% read-traffic reduction vs unpacked.
4. **M3 - 12 weeks.** Manual override API + runbook automation. Target: < 5
   min recovery from a shard-leader loss without paging the algo team.
5. **M4 - 16 weeks.** Multi-region replication. Target: 99.99% availability
   on pacing reads.

## Success metrics

| Metric                          | Today  | M1     | M3     |
| ------------------------------- | ------ | ------ | ------ |
| daily-budget accuracy           | n/a    | ±2%    | ±1%    |
| overflow rate                   | n/a    | <0.1%  | <0.05% |
| pacing read p99                 | 5 ms   | 2 ms   | <1 ms  |
| read traffic vs unpacked        | 1.0x   | 1.0x   | 0.4x   |
| shard leader uptime             | n/a    | 99.9%  | 99.95% |
