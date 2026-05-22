# PRODUCT — p2-stream-data-freshness

## One-liner
A Kafka -> Flink -> Hudi-style streaming ingestion service that keeps source-to-queryable
lag under five minutes while honoring exactly-effectively-once correctness across
checkpoints, with row-group compaction that collapses small files an order of
magnitude faster than the record-level baseline.

## Personas

### Streaming Infra Engineer (primary)
- **Owns**: the Flink topology, Kafka consumer fairness, checkpoint coordinator,
  Hudi commit semantics.
- **Pain today**: small-file explosion drives compaction wall-time past the
  checkpoint interval; one hot partition starves the rest of the round-robin.
- **Wins with p2**: row-group compaction reduces work units > 10x at the same
  output; fair polling caps p99 partition lag; embedded checkpoint IDs in
  commits eliminate the skip/dup-on-failover ambiguity.

### Data Platform Owner
- **Owns**: dataset SLAs, schema registry, $/TB ingested, downstream contracts
  with ML/analytics teams.
- **Pain today**: every freshness regression turns into a fire drill across
  three teams (producer, broker, sink); no single dashboard answers "is the
  table behind by N minutes?".
- **Wins with p2**: `/freshness` per dataset; `data_freshness_seconds`
  histogram is the canonical SLI; compaction cost is a first-class metric.

### SRE / On-call
- **Owns**: pager, runbook, rollout, capacity.
- **Pain today**: no clean way to drain a dataset's pipeline for maintenance;
  rebalances cascade across consumer groups.
- **Wins with p2**: `/compact` is idempotent and safe to invoke from a
  runbook; `/status` exposes queue depth and last-compact timestamp at a
  glance; pause/resume planned in v1.1.

## Features (in scope for the prototype)

1. **Ingest** — `POST /events` accepts `{key, value}` payloads, stamps an
   ingest timestamp, appends to the in-memory buffer that stands in for the
   Flink operator state. Increments `events_ingested_total`.
2. **Freshness query** — `GET /freshness` returns the current source->queryable
   lag and live queue depth. Backed by `data_freshness_seconds` histogram —
   the SLI alerts page off this metric.
3. **Compaction** — `POST /compact` collapses the buffer using the row-group
   strategy: dedup by key, keep latest timestamp. Records the compaction run
   and the number of files collapsed.
4. **Dedup** — implicit in compaction: out-of-order events with the same key
   are reduced to a single latest-wins row. Property-tested against the
   simulator's record-level baseline.
5. **Status** — `GET /status` exposes queue depth and last-compact wall-clock
   for runbook checks and dashboards.

## Non-goals

- **No actual Kafka or Hudi.** The prototype runs entirely in-process; the
  simulator (`ingestionnext_sim.py`) is the reference for partition/skew/
  checkpoint logic, the FastAPI service is the SLI/observability surface.
- **No multi-dataset isolation.** Single logical pipeline; per-dataset
  partition routing is a v2 ADR.
- **No exactly-once with the broker.** Checkpoint IDs are embedded in commits
  (effectively-once at the sink); we do not run Kafka transactions.
- **No read path.** Freshness is observed by the pipeline itself, not by a
  downstream query engine — that's a separate service.
- **No schema enforcement.** Producers own schema validity via the registry.
