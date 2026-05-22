# IngestionNext-Style Streaming Freshness Pipeline — Proposal

> One-pager that answers: who needs this, how big is the prize, what infra leverage does the design unlock.

## 1. Business use case

**Problem.** Batch ingestion to the data lake leaves analytics, ML training data, and operational decisions hours-to-days stale. Experiment velocity stalls, fraud and ad pacing react too slowly, and on-call teams firefight backlogs every time a partition skews or a checkpoint slips. Streaming ingestion is supposed to fix this, but small Parquet files, partition skew, and checkpoint/commit misalignment turn it into an even worse operational story without the right controls.

**Primary users / consumers.** Analytics engineers (Trino/Presto query freshness), ML training pipelines (feature freshness for ranking/personalization), and rider/eater-facing operational dashboards. Internal "data platform" team is the operator.

**Existing alternatives.** Stock Hudi/Iceberg + Flink (no fair-poll, no row-group compaction tuning, no checkpoint-aware commit metadata); Spark Structured Streaming (micro-batch latency floor); managed services like AWS Glue or Databricks DLT (less control over compaction policy and operational scale).

**Success criteria (12-month).** End-to-end source-to-sink freshness p99 under 5 minutes on 90% of datasets; compute cost down 25% vs batch ETL baseline; compaction wall-clock down 10x; zero skip/dup events through any single rolling restart.

## 2. Opportunity sizing

| Layer | Definition | Value | Source / Assumption |
|---|---|---|---|
| **TAM** | Streaming data infra + lakehouse tooling | $32B | IDC 2025 streaming + lakehouse forecast; Confluent/Databricks/Snowflake addressable |
| **SAM** | Large data platforms running >1k streaming jobs | $6B | Top-200 enterprises with petabyte data lakes |
| **SOM** | Realistic capture in 3 years | $80M | Internal platform serving ~30 teams + 2 external design-partner platforms |
| **Internal value** | ML feature freshness + analytics agility | $18M/yr | 25% compute savings on ~$50M lake spend + 8 FTE on-call reduction (~$2M) + experiment velocity proxy |

**Demand signal.** Three pilot teams (ads pacing, fraud, marketplace pricing) have signed up with 60% of current batch ETL volume slated for migration; ML feature owners report 40% of model staleness incidents trace to ingest lag.

## 3. Infra performance boost (quantified)

Baseline = batch Hive/Spark ETL + naive streaming attempt with greedy poll and record-level compaction.

| Metric | Baseline | Target (this service) | Δ | How |
|---|---|---|---|---|
| Freshness lag (source→queryable) p99 | 6 hours | 5 min | -98% | Streaming commits + row-group compaction |
| Per-partition lag p99 | 700+ events | <50 events | -90%+ | Round-robin poll + pause/resume |
| Compaction work units | 1.9M | 285k | -85% | Row-group merge vs record-by-record |
| Skip/dup events on failover | ~1k per restart | 0 | -100% | checkpoint_id embedded in commit metadata |
| Compute cost vs batch | 100% | 75% | -25% | Incremental processing, no full-table rewrites |
| Availability | 99.0% | 99.9% | + | Regional failover + batch fallback for cold datasets |

**Why these numbers are achievable.**
- Row-group merge avoids re-encoding every record; only file-level metadata is rewritten — Uber's reported 10x compaction speedup ground-truths this.
- Fair partition consumption with pause/resume bounds the lag tail even under transient slowdowns (GC pauses, hot keys).
- Embedding `checkpoint_id` into commit metadata makes deterministic recovery feasible, eliminating the at-least-once skip/dup tradeoff.

## 4. Risk & non-goals

- **Non-goals.** No multi-region active-active in v1 (single primary + warm standby); no streaming SQL surface; no schema-evolving compaction (identical-schema-only).
- **Top risks.** Hudi/Iceberg internals churn breaking compaction assumptions; control plane scale (1000s of datasets) requires its own operational lift; cold-start ingest backfill from batch fallback can spike storage.
- **Migration cost.** ~2 weeks per producer team to switch from batch insert to streaming sink; coordinated cutover with downstream Trino/Spark consumers.

## 5. Decision asks

- [ ] Headcount: 5 eng for 9 months (3 platform, 1 SRE, 1 schema/metadata).
- [ ] Budget: $1.2M for Kafka/Flink capacity + lake storage growth headroom.
- [ ] Cross-team dependency from: catalog/metadata, query engine (Trino), ML feature platform.

---
*Last updated: 2026-05-21. Owner: Data Platform / Streaming Ingest.*
