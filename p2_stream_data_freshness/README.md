# Streaming Data Freshness Prototype

Mini “IngestionNext-like” simulator to demonstrate streaming ingestion correctness and operational scalability issues (small files, partition skew, checkpoint/commit sync) and the fixes Uber highlighted.

## One-Screen Summary (10 lines)
- Problem: Batch ingestion to the data lake was hours/days stale, slowing experiments/models/decisions.
- Change: Kafka → Flink streaming jobs → Hudi lake + control plane for thousands of jobs.
- Result: Freshness hours→minutes; compute cut ~25%; compaction >10x faster via row-group merge.
- Prototype goal: Teach streaming ingestion correctness + operational scalability (small files, skew, ckpt/commit).
- Core risks: small Parquet files, partition skew, checkpoint/commit misalignment, regional failover/batch fallback.
- Core fixes: row-group compaction, fair partition consumption, embed checkpoint_id in commit metadata.
- Success metric: freshness + completeness source→sink; minutes-level freshness; lower compute than batch.
- Data plane: Kafka events → Flink-like consumers → Hudi-like writer (commits, rollbacks).
- Control plane idea: lifecycle + config + health for many datasets; not fully built here, only hinted.

## Prototype Overview
- Source: KafkaSim with 64 partitions, skewed traffic, occasional schema changes.
- Processing: 16 “subtasks”; baseline greedy poll vs improved round-robin fairness with pause/resume.
- Sink: HudiWriterSim emits small files per schema and commits (optionally with checkpoint IDs).
- Compaction: Baseline record-by-record vs improved row-group merge (identical-schema-only).
- Reliability: Failure injection; baseline has checkpoint/commit mismatch; improved embeds checkpoint_id for deterministic recovery.
- Metrics: freshness_lag_proxy, p99_partition_lag, compaction_work_units, skip_or_dup_events.

## Files
- `ingestionnext_sim.py` — simulator, benchmarks, baseline vs improved table.
- `README.md` — this doc + flashcards.

## Run
```bash
python3 ingestionnext_sim.py
```

## Sample Output (simulated/illustrative)
```
=== IngestionNext Prototype (Simulated) ===
Metric                           Baseline     Improved        Delta
freshness_lag_proxy                139.00         7.00      -132.00
p99_partition_lag                  702.40         0.00      -702.40
compaction_work_units          1909730.00    285350.00  -1624380.00
skip_or_dup_events                1000.00         0.00     -1000.00
```
Notes: Row-group compaction stands in for >10x faster compaction; fairness collapses P99 lag; skip/dup eliminated by correlating commits with checkpoints. All numbers are simulated for teaching.

## Constraints (force the techniques)
- Streaming writes create many small files ⇒ need faster compaction (row-group merge).
- Skewed partitions + pauses ⇒ need fair polling (round-robin, pause/resume, per-partition quota).
- Failures mid-stream ⇒ need checkpoint/commit synchronization (embed checkpoint_id).
- Schema evolution risk ⇒ compact only identical-schema files (no masking/padding).

## How it maps to the post’s challenges
- Small files / slow compaction → `HudiWriterSim.compact(mode="rowgroup")` avoids recompressing every record.
- Partition skew → `KafkaSim.poll_fair()` balances partitions and supports pause/resume for “GC pauses”.
- Checkpoint/commit sync → `CommitMeta.checkpoint_id` stored on improved path to avoid skip/dup after failure.

## Flashcards (copy/paste)
- Problem → Streaming ingestion to cut freshness from hours/days to minutes for analytics/ML.
- Why streaming → Batch delays blocked iteration speed and decision-making.
- Data plane → Kafka → Flink → Hudi (txn commits/rollbacks/time travel).
- Small files → Many tiny Parquet files degrade queries and metadata overhead.
- Partition skew cause → Short-lived slowdowns (e.g., GC pauses) unbalance partition consumption.
- Checkpoint/commit risk → Misalignment causes skip/dup on recovery.
- Small-file fix → Row-group-level compaction; identical-schema-only merges.
- Skew fix → Round-robin polling, pause/resume, per-partition quotas, per-partition lag metrics.
- Recovery fix → Embed checkpoint IDs in commit metadata for deterministic rollback/restart.
- Benchmark signals → Freshness lag proxy, P99 partition lag, compaction work, skip/dup count.
