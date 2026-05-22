# Flashcards

## Problem & Challenges
1. What problem does OpenSearch solve vs Lucene HNSW for Uber? → More ANN options and FAISS path for GPU acceleration; Lucene HNSW lacked flexibility and native GPU support.
2. Dataset scale targeted? → >1.5B items; ~400-dim vectors.
3. Baseline full-ingest time? → 12.5 hours with defaults.
4. Why heavy disk I/O during ingest? → Frequent refresh/flush created many small segments and compaction churn.
5. Latency target context? → ~100ms P99 at ~2K QPS.
6. What if the KNN graph does not fit memory? → Queries hit disk and can take tens of seconds; circuit breaker risk.
7. Why blue/green for rebuilds? → Index build is resource intensive; separate cluster avoids serving regressions.

## Knobs & Settings
1. Where is refresh disabled? → `index.refresh_interval: -1` during bulk ingest.
2. Increase native KNN index creation threads? → `knn.algo_param.index_thread_qty`.
3. Guard memory for KNN graph? → `knn.memory.circuit_breaker.limit` (% of memory outside JVM heap).

## Tradeoffs & Effects
1. What is given up by reducing refresh/flush frequency? → Fewer near-real-time searchable segments while ingesting.
2. Shards vs nodes? → More shards increases parallelism until shard count exceeds nodes; after that aggregation overhead grows.
3. Replicas for tail latency? → Replicas let queries avoid the slowest node in fanout.
4. CSS effect in this case? → Higher CPU, saturated QPS dropped 10K→7K, and no clear P99 gain at 2K QPS.

## Benchmarks to Watch
1. Indexing lift metric? → Ingest wall time (12h→2.5h).
2. Query lift metric? → P99 at 2K QPS (250ms→<120ms).
3. What invalidates query tuning conclusions? → If the KNN graph leaves memory, disk I/O dominates and hides other effects.
