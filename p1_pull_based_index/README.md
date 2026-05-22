# Pull-Based Ingestion Prototype

## 0) One-Screen Summary (≤10 lines)
- Problem: Push-based indexing (clients write directly to the search cluster) struggles with spikes/backpressure, no priority control, and hard replay for recovery/migration.
- Change: Prototype of pull-based ingestion inspired by OpenSearch 3.0 (experimental): shards pull from Kafka/Kinesis-style logs with shard↔partition 1:1, blocking queue + processor + ingestion engine, no-op translog (stream is durability).
- Result: Spikes become lag (catch-up) instead of errors/drops; removing translog/sync replication overhead reduces hot-path write pressure/latency risk.
- Single takeaway: Teach pull-based stream indexing with shard-safe checkpoint recovery (batchStartPointer) + external versioning to stay correct under spikes, failures, and out-of-order events.

## 1) Macro View
- Business need: Highly available, low-latency search with fresh global view (multi-region active-active).
- Pain point: Push ingestion forces every client to handle backpressure/retries; spikes cause errors/data loss; replay for restore/migration is brittle.
- Success: Spikes are absorbed by durable buffer → eventual catch-up; easy replay; globally consistent ingestion.
- Data plane: poll from stream → bounded queue (backpressure) → processors → ingestion engine; control plane: pause/resume/reset offsets + failure policies.
- Invariants: Stream is source of truth (no-op translog); recovery uses batchStartPointer; external versioning protects against out-of-order updates.
- Challenges if violated: ingestion spikes cause drops; inconsistent client backpressure; no priority; replay complexity; translog growth; sync-replication latency; wrong shard↔partition mapping; unsafe checkpoints skipping docs; stale overwrites without versioning; drop vs block failure policy tradeoff.

## 2) Micro View (Prototype)
- Goal: Mini streaming-to-index system with pull-based ingestion, blocking queues, external versioning, and safe checkpoint (batchStartPointer = min processed offset across writer threads).
- Event model: `{doc_id, version, op(upsert/delete placeholder), payload, produced_ts, stream_offset}` with partition = `doc_id % partitions`.
- Constraints mirror post: tolerate bursty producers without ingestion errors; no local WAL durability; multi-writer parallelism; correctness under out-of-order events.
- Benchmark: measure drops, lag (`produced_offset - consumed_offset`), and P50/P99 latency. Workload uses bursty concurrent producers with some out-of-order versions.
- Expected: Push baseline drops under spikes; pull-based buffers with temporary lag and catches up; versioning prevents stale overwrites.

## 3) Prototype Code
- `pull_vs_push_ingestion_demo.py`: runnable single-file demo (Python 3.10+). Includes:
  - Push baseline with capacity and hot-path overhead (models translog + sync replication), showing drops under spikes.
  - Kafka-like `PartitionLog`, pull consumer loops, bounded queues, writer threads, ingestion engine with external versioning.
  - Safe checkpoint (`batchStartPointer`) = min processed offset across writer threads.
  - Benchmark harness that prints comparative metrics; tune parameters in `benchmark()` to amplify effects.
- Run: `python pull_vs_push_ingestion_demo.py`

### Real Kafka (KRaft) version
- Prereqs: Java installed (already present), `kafka_2.13-3.7.0.tgz` downloaded to repo root (already pulled), and `.venv` with `kafka-python` (`python3 -m venv .venv && .venv/bin/pip install -r requirements.txt`).
- Start Kafka: `./scripts/kafka_start.sh` (formats storage on first run). Stop: `./scripts/kafka_stop.sh`.
- Run real-Kafka prototype: `./.venv/bin/python kafka_pull_ingestion_demo.py`
- Topic: `pull_ingest_demo` (auto-created); uses per-partition queues, writer threads, manual commits, external versioning, and safe checkpoint (`batchStartPointer` = min processed offset across partitions).

## 4) Flashcards (Copy/Paste)
- Problem solved: Pull ingestion turns spikes into buffered lag vs push rejection/errors.
- Why push is hard: every client must implement backpressure/retries; recovery/migration replay is brittle.
- Why no-op translog: durability handled by stream (Kafka/Kinesis), so hot path sheds WAL cost.
- Shard↔partition: static 1:1 mapping for deterministic consumption.
- batchStartPointer: safe checkpoint = minimum processed offset across writer threads; avoids skipping docs on recovery.
- External versioning: prevents out-of-order updates from overwriting newer state.
- Drop vs block failure policy: drop discards bad messages but continues; block preserves strictness but can stall.

## 5) Deliverables Checklist
- ✅ Prototype problem statement and constraints
- ✅ Skeleton + answer-key code in one file
- ✅ Benchmark harness (push vs pull comparison)
- ✅ Example run defaults and flashcards
