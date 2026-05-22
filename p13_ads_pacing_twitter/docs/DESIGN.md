# Twitter-Style Ads Pacing Service — Design Doc

Status: design prototype; productionization scaffolding deferred.
Companion to `PROPOSAL.md`. Covers the four engineering anchors:
**(1) Service KPIs** · **(2) Interface** · **(3) Modules** · **(4) Key design decisions**.

## 1. Service KPIs (SLOs / SLIs)

| Tier | Metric | Target | Measurement | Error budget | Alert at |
|---|---|---|---|---|---|
| Accuracy | pacing within ±% of daily budget | ±2% | end-of-day diff | — | > ±5% |
| Reliability | budget overflow rate | < 0.1% | overflowed / campaigns | 0.1% | > 0.5% |
| Latency | pacing decision read p99 | < 1 ms | local cache read | — | > 5 ms |
| Throughput | pacing param publish | per campaign per 10 s | scheduler heartbeat | — | missed 2 cycles |
| Read traffic | experiment read reduction | ≥ 60% | (baseline - current) / baseline | — | < 40% |
| Availability | shard leader uptime | ≥ 99.95% | active leaders / shards | 22 min/mo | < 99.9% |
| Cost | $ / 1B served ads | < $15 | (controller$ + cache$) / served | — | > $25 |

**SLO derivation.** ±2% accuracy lines up with advertiser expectations on daily-budget delivery. <0.1% overflow is a finance/legal-driven hard line. Read p99 <1 ms means decisions never block on remote.

## 2. Interface

### 2.1 REST API (sketch from `main.py`)

| Method | Path | Purpose | Request | Response | Errors |
|---|---|---|---|---|---|
| GET | `/health` | Liveness | — | `{"status":"ok"}` | 503 |
| GET | `/v1/pacing/{campaign_id}` | Current pacing params | — | `{rate, budget_remaining, snapshot_ts}` | 404 |
| POST | `/v1/pacing/{campaign_id}/override` | Manual override | `{rate, ttl_s, reason}` | `{applied: true}` | 4xx |
| GET | `/v1/shards/{shard_id}/leader` | Who's the leader | — | `{leader, lease_ts}` | 404 |
| GET | `/metrics` | Prometheus | — | text/plain | — |

### 2.2 Event interface

| Topic / Stream | Direction | Schema | Partition key | Retention |
|---|---|---|---|---|
| `pacing.params` | out | `{campaign_id, rate, snapshot_ts}` | account_id (24-way) | compacted |
| `spend.events` | in | `{campaign_id, amount, ts}` | campaign_id | 7 d |
| `pacing.override` | in | `{campaign_id, rate, ttl, reason}` | campaign_id | 30 d |

### 2.3 Backwards-compatibility policy

- Params schema additive only.
- Shard count (24) is a config; rebalance is a controlled operation with double-write window.

## 3. Module map

Sketched from `main.py`:

```
src/pacing/
├── controller.py        # time-based recompute (10s per campaign)
├── sharder.py           # 24-way account sharding
├── leader_election.py   # single-writer per shard
├── experiment_pack.py   # pack experiment data per campaign + prefetch
├── snapshot_store.py    # pacing snapshot (Kafka compacted topic)
├── override.py          # manual override hook
└── benchmark.py         # remote-ops + read-traffic comparison
```

| Module | Responsibility | Stable contract | Notes |
|---|---|---|---|
| `controller.py` | Per-campaign pacing math | `compute(state) → params` | Pluggable algo |
| `sharder.py` | Account → shard mapping | hash function | Stable mapping |
| `leader_election.py` | Single writer per shard | lease + heartbeat | Standard primitive |
| `experiment_pack.py` | Pack + prefetch | per-campaign bundle | Cache-friendly |
| `snapshot_store.py` | Param publish | compacted topic | Serving reads here |
| `override.py` | Operator override | TTL'd entries | Audit log |

Dependency direction: `controller → leader_election → snapshot_store`. `experiment_pack` feeds `controller`. No back-edges.

## 4. Key design decisions (ADR-lite)

### ADR-001 — Time-based 10 s controller over per-request pacing

- **Context.** Per-request pacing fetches were the dominant KV read load; pacing math doesn't actually need request granularity.
- **Options considered.**
  1. Per-request fetch (baseline).
  2. Time-based recompute every 10 s; serving reads local snapshot.
  3. Hybrid: time-based + per-request top-up on hot campaigns.
- **Decision.** Option 2 — 10 s cadence is the published Twitter cadence.
- **Trade-off accepted.** Up to 10 s of staleness; small overshoot risk on surge.
- **Reversal cost.** Medium — fall back to hybrid if surges become common.

### ADR-002 — 24-way account sharding with leader election

- **Context.** Single-writer-per-shard avoids race conditions on pacing state, but we need horizontal scale.
- **Options considered.**
  1. Single global writer (bottleneck).
  2. Per-campaign locking (high contention).
  3. Shard by account, leader per shard.
- **Decision.** Option 3 — 24 shards × single leader; account-level locality.
- **Trade-off accepted.** Hot-account shard imbalance; leader election dependency.
- **Reversal cost.** Medium — reshard requires double-write window.

### ADR-003 — Pack experiment data per campaign + prefetch

- **Context.** Experiment lookups were a sizable chunk of remote reads; packing reduces fanout.
- **Options considered.**
  1. Per-experiment lookup (baseline).
  2. Pack all experiments per campaign into one record + prefetch on controller tick.
  3. Push experiment changes via event.
- **Decision.** Option 2 — packed + prefetched on the 10 s cycle.
- **Trade-off accepted.** Slightly larger record; per-campaign packing job.
- **Reversal cost.** Low.

## 5. Failure modes & mitigations

| Failure | Detection | Mitigation | Owner |
|---|---|---|---|
| Leader loss on shard | lease expiry | re-elect within seconds; warm standby | service |
| Snapshot publish stuck | last_publish_ts age | alert; fallback to last-good snapshot at serving | service |
| Pacing staleness during surge | budget_overflow_rate | shorten cycle on hot campaigns; hybrid mode | service |
| Experiment-pack schema drift | parse_error rate | versioned schema, quarantine | service |
| Override floods | override_rate alert | rate-limit; require ops approval | service |

## 6. Open questions

- Cycle length 10 s — could we drop to 2 s with batching, or does that re-introduce KV pressure?
- Cross-shard campaigns (multi-account) — how do we handle them cleanly?

---
*Last updated: 2026-05-21. Owner: Ads Platform / Pacing.*
