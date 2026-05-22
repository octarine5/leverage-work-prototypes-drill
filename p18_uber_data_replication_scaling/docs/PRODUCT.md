# PRODUCT — Uber Data Replication Scaling

## Problem
Uber's HiveSync moves petabytes of Hive table data per day across HDFS clusters via DistCp. Before optimization, Copy Listing (per-file `getFileBlockLocations` calls against the NameNode) dominated 90% of submission latency, sequential file concat in the Copy Committer pinned p99 tail to 30+ minutes for directories with 500K+ files, and ~52% of jobs paid full YARN container + JVM startup cost for trivial transfers. Replication lag broke downstream SLAs and starved batch ETL.

## Goal
Cut DistCp end-to-end latency at the p99 tail by 1.5–2x and eliminate hundreds of thousands of redundant container launches per day, without changing the public HiveSync job contract or DistCp split correctness.

## Personas
- **Data platform engineer** — owns HiveSync, tunes thread pools, watches NameNode load. Cares about queue depth, listing p99, committer p99, container churn.
- **Hive table owner** — submits replication jobs, expects their table to land at the dst cluster before downstream Airflow DAGs fire. Cares about per-job wall time and freshness SLA.
- **Ops / SRE** — on-call for replication lag pages. Cares about saturation signals (NameNode RPC, YARN container queue) and being able to drain / pause cleanly.

## Non-goals
- Replacing DistCp with a new copy engine.
- Cross-region encryption or schema evolution (handled elsewhere in HiveSync).
- Real-time / streaming replication — this is bulk batch.

## Success metrics
- Copy Listing p99 latency: -60% (matches blog claim with 6 listing threads).
- Copy Committer mean latency: -97% on multi-block files (10 committer threads).
- Container allocations saved/day: ~268K (small-job Uber-task path).
- No regression in DistCp split ordering or sequence-file correctness.

## Out-of-scope risks accepted
- Per-job AM JVM heap is now larger (listing runs in-AM, not on shared server). Mitigated by scaling AM heap and capping listing thread pool.
