# Uber-Style OpenSearch Vector Tuning Simulator

Prototype that captures the tuning levers from Uber's billion-scale vector search migration to Amazon OpenSearch. The goal is to practice how index/cluster knobs trade ingestion throughput versus query P99 for high-dimensional KNN workloads.

## One-Screen Summary
- Problem: Lucene HNSW limited algorithm choices and had no native GPU path for high-dim vectors, blocking semantic search scale.
- Change: Move to OpenSearch vector search (ANN options + FAISS) and build a batch pipeline: Hive transform → Spark bulk ingest → OpenSearch + FAISS serving.
- Result anchors (reported): ingest 12h → 2.5h; P99 250ms → <120ms (at ~2K QPS context); index size 11TB → 4TB by disabling `_source` + doc_values.
- Prototype takeaway: exposes the ingestion, I/O/segment, and query parallelism/memory knobs to show how they move wall time and P99.

## Macro View (Business → Mental Model → Landscape → Challenges)
- Business goal: semantic retrieval across >1.5B items with ~400-dim vectors; UX target ~100ms P99 at ~2K QPS.
- Pain: Lucene HNSW lacked ANN flexibility and native GPU; indexing was CPU heavy and slow to iterate.
- Data plane: Spark bulk indexing; KNN graph build; query fanout across shards/nodes; FAISS integration path.
- Control plane knobs: Spark partitions, `knn.algo_param.index_thread_qty`, refresh/flush/merge policy, shard/replica/K, memory circuit breaker, cluster-size symmetry (shards vs nodes), CSS toggle.
- Core challenges: CPU-heavy HNSW build, I/O amplification from refresh/flush/merge churn, shard/replica/K tradeoffs for P99, keeping KNN graph in memory, and blue/green reindex to avoid tail regressions.

## Micro View (Prototype Outline)
- Language: Python simulator (scaled counts for local runs).
- Simulates:
  - Ingestion CPU vs I/O amplification from refresh/flush/merge settings and index build threads.
  - Query P99 under shard/node parallelism, replica smoothing, K, memory-fit cliff, and CSS saturation effect.
- Benchmarks: baseline vs tuned configs; prints ingest seconds, I/O amplification, storage size factor, P99, and saturated QPS.
- Assumptions: formulas are illustrative but knobs and qualitative effects mirror the blog’s described behaviors.

## Files
- `uber_opensearch_vector_tuning_sim.py` — runnable simulator with baseline and tuned configs plus a grid helper.
- `flashcards.md` — copy/paste flashcards of the key takeaways and knobs.

## Quickstart
```bash
python uber_opensearch_vector_tuning_sim.py
```

Expected output (example):
```
=== Uber OpenSearch Vector Search Tuning (Simulation) ===
Mode       Ingest(s)   I/O amp  SizeFac    P99(ms)   SatQPS
BASE          10.80    10.80     1.00      500.0    10000
TUNED          0.09     1.45     0.36      221.8    10000
TUNED+CSS      0.09     1.45     0.36      221.8     7000
NO-MEM-FIT     0.09     1.45     0.36    20000.0      500

Post-reported (real) outcome anchors:
- Ingestion: 12h → 2.5h
- Query P99: 250ms → <120ms
- Index size: 11TB → 4TB (disable _source + doc_values)
```

## How to Use the Simulator
- Tweak `IndexConfig` to see how refresh/flush/merge policies, source/doc_values, and index build threads change ingest wall time and I/O amplification.
- Tweak `ClusterConfig` to see shard/node parallelism, replicas, K, CSS, and memory-fit impacts on P99 and saturated QPS.
- Extend `run_benchmark_grid()` to sweep ranges for classroom or interview exercises.

## Constraints Mirrored from the Blog
- Accelerate ingest by increasing compute parallelism (`spark_partitions`, `index_thread_qty`) and reducing refresh/flush/merge churn.
- Reduce I/O amplification by adjusting segment size and merge policy.
- Hit query P99 targets by balancing shard/node symmetry, replicas, K, and ensuring the KNN graph fits in memory; avoiding the disk I/O cliff.
- Keep serving stable during rebuilds via blue/green swaps (modeled conceptually, not implemented as infra).

## Notes
- Everything here is illustrative; no real OpenSearch cluster is touched.
- Default to ASCII; no external dependencies beyond Python 3.8+.
