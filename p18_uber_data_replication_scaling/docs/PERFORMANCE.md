# PERFORMANCE — Uber Data Replication Scaling

This prototype has two layers of performance signal: a **real** FastAPI control-plane shim (`app.py`) that was load-tested with Locust, and **projected (📐)** numbers for the underlying HDFS + Hive DistCp data plane that the shim represents.

## Real — FastAPI shim load test
Locust headless, 10 users, ramp 2/s, 30s, `--host http://127.0.0.1:8414`. Single-process uvicorn on macOS / Python 3.14.

| Metric                  | Value          |
|-------------------------|----------------|
| Total requests          | 910            |
| Failures                | 0 (0.00%)      |
| Aggregate RPS           | 30.61 req/s    |
| POST /replicate count   | 837            |
| GET /status count       | 73             |
| Latency p50             | 2 ms           |
| Latency p90             | 5 ms           |
| Latency p95             | 7 ms           |
| Latency p99             | 8 ms           |
| Latency p99.9           | 15 ms          |
| Latency max             | 15 ms          |
| Final job count         | 838            |
| Files "replicated"      | 88,050         |

The shim only records job metadata in a dict; it does no actual file I/O. These numbers establish that the control-plane envelope (FastAPI + Pydantic + observability middleware) is not a bottleneck at the modeled scale.

## 📐 Projected — DistCp data plane at Uber production scale
Derived from the blog post and the in-repo `prototype.py` baseline-vs-improved benchmark. All numbers below are projections for the real HDFS + Hive system, not measured in this shim.

| Phase                           | Baseline (📐)    | Optimized (📐) | Improvement |
|---------------------------------|------------------|----------------|-------------|
| Copy Listing p99                | ~baseline        | -60%           | 6 listing threads |
| Copy Listing max                | ~baseline        | -75%           | 6 listing threads |
| Copy Committer mean (multi-block dirs) | up to 30 min concat | -97.29%   | 10 committer threads |
| Container allocations / day     | ~268K small-job launches | ~0     | Uber-task path skips YARN container + JVM startup for jobs <512MB AND <200 files |
| Job-submission latency share    | listing = 90% of submit | listing moved to AM | shared HDFS-client lock removed |

## How the two layers connect
- `/replicate` records `listing_ms = file_count * 0.2` and `commit_ms = file_count * 0.5`. These are illustrative ratios — they encode the relative cost of the two phases, not absolute production timings.
- The 6-thread listing and 10-thread committer thread-pool sizes from the blog are implemented end-to-end in `prototype.py` (`ImprovedDistCp.copy_listing` / `copy_committer`). Sweep is in `run_thread_scaling_experiment`.

## Saturation signals to watch in production
- NameNode RPC queue depth (listing parallelism is the new dominant caller of `getFileBlockLocations`).
- AM JVM heap (listing now runs inside the AM, not the shared HiveSync server).
- YARN pending-container count (should drop as uber-task absorbs ~52% of jobs).
- Per-cluster sequence-file write throughput (single writer thread is the listing serializer).

## Known limits of the shim
- Single-process uvicorn; no real concurrency story for the data plane.
- In-memory `_jobs` dict — restart loses all state.
- No back-pressure: the shim accepts replicate calls at line rate even though the modeled work would queue against YARN.
