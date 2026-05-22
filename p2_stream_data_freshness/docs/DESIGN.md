# IngestionNext-Style Streaming Freshness Pipeline — Design Doc

Status: design prototype; productionization scaffolding deferred.
Companion to `PROPOSAL.md`. Covers the four engineering anchors:
**(1) Service KPIs** · **(2) Interface** · **(3) Modules** · **(4) Key design decisions**.

## 1. Service KPIs (SLOs / SLIs)

| Tier | Metric | Target | Measurement | Error budget | Alert at |
|---|---|---|---|---|---|
| Freshness | source→queryable lag p99 | < 5 min | `data_freshness_seconds{quantile="0.99"}` | 0.1% of windows | > 10 min for 10 min |
| Freshness | per-partition lag p99 | < 50 events | `partition_lag_events{quantile="0.99"}` | — | > 200 events |
| Throughput | sustained ingest | ≥ 2M events/s aggregate | `rate(events_consumed_total[1m])` | — | < 80% for 10 min |
| Correctness | skip/dup events post-failover | 0 | diff of commit history vs source watermark | 0 | any non-zero |
| Compute | $/TB ingested | < $1.50 | (kafka$ + flink$ + storage$) / TB | — | > 2.25 for 1 day |
| Compaction | work units per commit | < 300k | `compaction_work_units` | — | > 600k |
| Availability | commit success rate | ≥ 99.9% | `1 - commit_fail/commit_total` | 43 min/mo | < 99.5% for 5 min |

**SLO derivation.** Freshness target pegged to ads pacing + ML feature owners (need <5 min); per-partition lag derived from queue-depth-to-latency conversion at avg event size; compaction work units from Uber's 10x baseline-vs-rowgroup signal.

## 2. Interface

### 2.1 Control plane API (sketch from `ingestionnext_sim.py`)

| Method | Path | Purpose | Request | Response | Errors |
|---|---|---|---|---|---|
| GET | `/health` | Liveness | — | `{"status":"ok"}` | 503 |
| GET | `/datasets/{id}/freshness` | Current lag for a dataset | path: dataset_id | `{lag_s, p99_lag, last_commit_ts}` | 404 |
| POST | `/datasets/{id}/pause` | Pause consumption (drain mode) | `{reason}` | `{state:"paused"}` | 409 |
| POST | `/datasets/{id}/resume` | Resume after pause | — | `{state:"running"}` | 409 |
| GET | `/commits/{checkpoint_id}` | Lookup commit by checkpoint | path | `CommitMeta` | 404 |
| GET | `/metrics` | Prometheus exposition | — | text/plain | — |

### 2.2 Event interface

| Topic / Stream | Direction | Schema | Partition key | Retention |
|---|---|---|---|---|
| `events.{domain}` | in | Avro w/ schema id | event entity id | 7 days |
| `commits.audit` | out | `{checkpoint_id, files[], schema_id, ts}` | dataset_id | 30 days |
| `commits.rollback` | out | `{checkpoint_id, reason}` | dataset_id | 30 days |

### 2.3 Backwards-compatibility policy

- Schema evolution: additive-only within a major schema version; compaction only merges identical-schema files.
- Commit metadata format: never strip fields, add under `ext.*`.
- Topic names versioned `v1/v2/`; consumers pin major version.

## 3. Module map

Sketched from the single-file `ingestionnext_sim.py`:

```
src/ingestionnext/
├── kafka_sim.py        # KafkaSim: 64 partitions, skewed traffic, poll_fair()
├── flink_consumer.py   # 16 subtasks; greedy poll (baseline) vs round-robin (improved)
├── hudi_writer.py      # HudiWriterSim: small-file emit + commit (with checkpoint_id)
├── compactor.py        # record-level (baseline) vs row-group merge (improved)
├── recovery.py         # checkpoint/commit reconciliation
├── metrics.py          # freshness_lag, p99_partition_lag, compaction_work, skip_or_dup
└── benchmark.py        # baseline vs improved harness
```

| Module | Responsibility | Stable contract | Notes |
|---|---|---|---|
| `kafka_sim.py` | Source partition simulation + fair poll | `poll()/poll_fair()` returns batch | Pause/resume hooks for GC/skew |
| `flink_consumer.py` | Per-subtask consumption loop | subtask → partition mapping | Round-robin path is the supported one |
| `hudi_writer.py` | Sink with txn commits | `CommitMeta{checkpoint_id, files, schema_id}` | Identical-schema files only per commit |
| `compactor.py` | File compaction | `compact(mode="rowgroup")` | Row-group merge is default |
| `recovery.py` | Crash-recovery reconciliation | reads commits.audit + checkpoint store | Used at startup |
| `metrics.py` | Metric emission | metric names + labels | One source of truth |

Dependency direction: `benchmark → flink_consumer → kafka_sim`, `flink_consumer → hudi_writer → compactor`. No back-edges.

## 4. Key design decisions (ADR-lite)

### ADR-001 — Row-group compaction over record-level recompression

- **Context.** Record-by-record compaction re-encodes every value; with thousands of small files per dataset per day, this is the dominant compute cost and the long pole on freshness.
- **Options considered.**
  1. Stay record-level; throw more CPU at it.
  2. Row-group merge of identical-schema files (no value-level rewrite).
  3. Async out-of-band rewrite (eventual; weaker freshness).
- **Decision.** Row-group merge (option 2), gated to identical-schema groups.
- **Trade-off accepted.** Cannot compact across schema versions; need separate schema-evolution path.
- **Reversal cost.** Low — compaction is an internal job; can revert per-dataset.

### ADR-002 — Fair partition polling with pause/resume

- **Context.** Greedy poll caused tail-partition starvation under transient slowdowns (GC pauses, hot keys), spiking per-partition lag to 700+ events.
- **Options considered.**
  1. Greedy first-available poll (baseline).
  2. Round-robin with per-partition quota.
  3. Round-robin + explicit pause/resume control.
- **Decision.** Option 3: round-robin + pause/resume, with per-partition quota as a cap.
- **Trade-off accepted.** Slightly higher per-poll coordination cost; needs partition-state cache.
- **Reversal cost.** Low — same consumer surface.

### ADR-003 — Embed `checkpoint_id` in commit metadata

- **Context.** Streaming sink commits and Flink checkpoints were independent; on crash, mismatch produced skip-or-dup events (~1k per restart in baseline).
- **Options considered.**
  1. Idempotent writes only (deduplicate downstream).
  2. Two-phase commit between Flink and Hudi.
  3. Embed checkpoint_id in CommitMeta and reconcile at recovery.
- **Decision.** Option 3 — cheap, deterministic, no extra coordinator.
- **Trade-off accepted.** Commit metadata schema must stay stable; recovery loop must always run.
- **Reversal cost.** Medium — old commits in audit log lack the field; need backfill or grace window.

## 5. Failure modes & mitigations

| Failure | Detection | Mitigation | Owner |
|---|---|---|---|
| Partition skew (GC pause) | per-partition lag alert | pause/resume + fair poll | service |
| Schema-incompatible compaction | compaction job error | quarantine + identical-schema-only filter | service |
| Checkpoint/commit drift on crash | recovery loop diff | rollback to last reconciled commit | service |
| Small-file explosion | file_count_per_dir alert | trigger row-group compaction | service |
| Regional outage | health probe + lag spike | failover to batch backfill path | platform |

## 6. Open questions

- How do we handle schema-evolution-driven file fragmentation: side-by-side compaction vs full rewrite?
- Control plane data model for 1000s of datasets — does it live in a separate metadata service?

---
*Last updated: 2026-05-21. Owner: Data Platform / Streaming Ingest.*
