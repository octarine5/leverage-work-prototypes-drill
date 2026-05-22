# SDLC — Uber Data Replication Scaling

## Phases
1. **Baseline measurement** — instrument the existing HiveSync job lifecycle. Emit per-phase timers (copy_listing, container_setup, copy_mapper, copy_committer) into the metrics store. Establish p50/p95/p99 baselines per phase and per workload band (small <512MB / medium / large >500K files).
2. **Move Copy Listing into the AM** — extract listing from the shared HiveSync server JVM into each job's Application Master container. Eliminates the single shared HDFS-client lock that was serializing all submissions. Ship behind a per-job feature flag.
3. **Parallelize Copy Listing** — producer pool of N=6 threads issuing `getFileBlockLocations`, single writer thread that drains the blocking queue into the sequence file (preserves split ordering, which DistCp depends on). Sweep N=1,2,4,6,8,12 in staging; pick 6 as the knee.
4. **Parallelize Copy Committer** — thread pool of N=10 each merging one file at a time. Concat of multi-block files is independent across files, so this is embarrassingly parallel. Validate that final file checksums match baseline.
5. **Uber-task small jobs** — for jobs where `total_size < 512MB AND file_count < 200`, set `mapreduce.job.ubertask.enable=true`, run the Copy Mapper inside the AM JVM, skip container allocation entirely.
6. **Rollout** — feature flags per cluster, 1% → 10% → 50% → 100% over two weeks. Watch NameNode RPC queue, YARN pending containers, replication SLA breach rate.

## Testing
- **Unit** — listing producer/writer keeps blocks in-order; uber-task threshold logic; committer concat correctness.
- **Integration** — end-to-end DistCp against a staging HDFS pair with synthetic 500K-file dir.
- **Load** — Locust against the control-plane `/replicate` endpoint at 10–50 RPS to validate the service envelope (this prototype).
- **Chaos** — kill AM mid-listing; verify retry produces identical sequence file.

## Rollback
Single feature flag per optimization. Reverting flips listing back to shared server and committer back to sequential. Uber-task disable just stops setting the ubertask config — falls back to normal container allocation.

## Observability
- Prometheus: `http_requests_total`, `http_request_duration_seconds`, plus phase histograms emitted by the AM.
- Logs: per-job structured log with `job_id`, `files`, `listing_ms`, `commit_ms`, `uber_task=bool`.
- Alerts: copy_listing p99 > 2x baseline, NameNode RPC queue > threshold, replication lag > SLA.
