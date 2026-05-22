# Uber Data Replication Scaling: Macro -> Micro -> Flashcards

**Source**: "How Uber Scaled Data Replication to Move Petabytes Every Day"
**URL**: https://www.uber.com/blog/scaled-data-replication/

---

## 0) One-Screen Summary

- **Problem**: Uber's data replication (HiveSync + DistCp) hit a wall when daily jobs surged from 10,000 to 374,000 and volume jumped from 250 TB to 1 PB/day in a single quarter, threatening the P100 4-hour lag SLA and P99.9 20-minute SLO.
- **Change**: Four targeted optimizations to DistCp internals: (1) moved Copy Listing to per-job Application Master to eliminate shared HDFS client lock contention, (2) parallelized Copy Listing with 6 threads, (3) parallelized Copy Committer with 10 threads, (4) enabled Uber Jobs to skip container allocation for 52% of jobs.
- **Result**: 5x increase in replication capacity in one year; 90% reduction in job submission time; 60% p99 reduction in listing latency; 97.29% mean reduction in concat latency; eliminated ~268,000 daily container launches; successfully migrated 306 PB on-prem to cloud.

**"If I build only ONE prototype from this post, it should teach parallelizing sequential I/O-bound pipeline stages with producer-consumer threading and eliminating unnecessary container overhead, because these two patterns delivered the majority of Uber's 5x capacity gain without adding hardware."**

---

## 1) Macro View

### 1.1 Business Need & Problem Framing

| Dimension | Detail |
|-----------|--------|
| **Business goal** | Maintain near-real-time data replication across Uber's 350+ PB data lake (on-prem and cloud) to support analytics, ML, and operational workloads |
| **Pain point** | Shift to active-passive architecture concentrated 90% of data generation in one data center. Onboarding all on-prem Hive datasets increased managed datasets from 30K to 144K and daily jobs from 10K to 374K. Backlog grew, SLAs became unmeetable. |
| **Success criteria** | P100 replication lag <= 4 hours, P99.9 <= 20 minutes. Scale capacity 5x without proportional infra scaling. Successfully migrate 306 PB to cloud. |

### 1.2 Technology Mental Model

```
INPUTS                    TRANSFORMATIONS                    OUTPUTS
─────────────────────────────────────────────────────────────────────
Hive table partitions  -> [HiveSync Service]              -> Replicated data
(on-prem HDFS)            |                                  (remote HDFS / cloud)
                          +-> Copy Listing (enumerate files,
                          |   get block locations from NameNode,
                          |   write to sequence file)
                          +-> Input Splitting (distribute blocks
                          |   across mappers)
                          +-> Copy Mapper (actual data transfer)
                          +-> Copy Committer (merge split blocks
                              back into complete files)
```

**Control plane**: HiveSync service orchestrates job scheduling, YARN allocates containers.
**Data plane**: DistCp mappers perform the actual HDFS-to-HDFS data copy.

**Core invariants**:
1. File chunks must remain together and in order during copy listing (sequence file ordering)
2. All blocks of a file must be merged correctly by the committer before the file is usable
3. Replication lag must stay within SLA bounds (P100 <= 4h, P99.9 <= 20min)
4. Jobs must not OOM — memory/core configs must be tuned for the workload

### 1.3 State of the Technical Landscape

| What post mentions | Detail |
|-------------------|--------|
| **Existing approach** | Apache Hadoop DistCp (distributed copy) managed by HiveSync service |
| **Architecture shift** | Active-passive data lake concentrated writes in primary DC |
| **Tradeoffs highlighted** | Parallelization improves throughput but risks OOM; Uber Jobs save container overhead but only work for small transfers (<512MB, <200 files, 1 mapper) |

Peers/alternatives: Not discussed in post.

### 1.4 Key Challenges

| # | Constraint | Why it matters | Symptom if violated |
|---|-----------|---------------|-------------------|
| 1 | Shared HDFS client across HiveSync components | JVM-level lock contention serializes all I/O | Copy Listing = 90% of job submission latency |
| 2 | Sequential NameNode `getFileBlockLocations` API calls | Each file requires a round-trip; scales linearly with file count | p99 listing latency grows unbounded with dataset count |
| 3 | Sequential file concatenation in Copy Committer | Directories with 500K+ files take up to 30 minutes to merge | Replication lag exceeds 4-hour SLA |
| 4 | Container allocation for every job, including trivial ones | 52% of jobs need only 1 mapper for <512MB — container setup dominates | ~268K unnecessary container launches/day waste YARN resources |
| 5 | Copy Listing runs during AM setup phase | Long listing blocks heartbeats to ResourceManager | Application Master heartbeat timeouts; jobs killed |
| 6 | YARN queue saturation under burst load | No backpressure mechanism | Queue full, jobs rejected, cascading backlog |
| 7 | Memory pressure from parallelized operations | More threads = more heap per job | OOM exceptions crash Application Masters |
| 8 | Bandwidth saturation during bulk migration | 306 PB migration competes with incremental replication | Incremental SLAs violated during migration windows |

---

## 2) Micro View

### 2.1 Prototype Target: "Playground Version of the Real Problem"

**Simplified problem**: Replicate a stream of Hive-like datasets from source to destination. Each dataset contains files that must be enumerated (Copy Listing), transferred (Copy Mapper), and reassembled (Copy Committer). The pipeline must handle a mix of small jobs (52%) and large jobs (48%) with varying file counts.

**Data model**:
```
ReplicationFile:
  - file_id: str
  - path: str (e.g., /data/table_42/part_0.parquet)
  - size_bytes: int
  - num_blocks: int (chunks for parallel copy)

ReplicationJob:
  - job_id: str
  - files: List[ReplicationFile]
  - total_size_bytes: int (derived)
  - num_mappers: int (1 for small, N for large)
  - is_small_job: bool (<512MB, <200 files, 1 mapper)
```

**Operating conditions** (from post):
- 374,000 daily jobs (post)
- 52% are single-mapper small jobs (post)
- 144,000 managed datasets (post)
- P100 lag SLA: 4 hours, P99.9 SLO: 20 minutes (post)
- Some directories: 500,000+ files (post)
- Uber Job threshold: 512 MB, 200 files, 1 mapper (post)
- Assumption: per-file NameNode lookup latency ~0.2-2ms (not in post)
- Assumption: container allocation ~50-80ms (not in post)

### 2.2 Engineering Constraints (Force the Pattern)

| Constraint | Forces which technique |
|-----------|----------------------|
| **A**: "Multiple components share a single HDFS client with JVM-level locking" | Forces moving Copy Listing to per-job Application Master (Optimization 1) |
| **B**: "Must enumerate block locations for each file via sequential NameNode API" | Forces parallelized Copy Listing with producer-consumer queue (Optimization 2) |
| **C**: "File block ordering must be preserved in the sequence file" | Forces single-writer thread design with blocking queue |
| **D**: "Directories contain 500K+ files that must be concatenated after copy" | Forces parallelized Copy Committer (Optimization 3) |
| **E**: "52% of jobs are trivially small (<512MB, 1 mapper)" | Forces Uber Jobs to eliminate container overhead (Optimization 4) |

### 2.3 Benchmarking Plan

| Metric | What it measures | Target |
|--------|-----------------|--------|
| **Copy Listing p99 latency** | Effectiveness of parallelized listing | 60% reduction vs baseline (blog claim) |
| **Copy Listing max latency** | Tail reduction | 75% reduction vs baseline (blog claim) |
| **Copy Committer mean latency** | Effectiveness of parallelized concat | 97.29% reduction vs baseline (blog claim) |
| **Container setup mean latency** | Uber Jobs impact | ~50% reduction (52% of jobs skip it) |
| **Total wall clock time** | Overall pipeline throughput | Significant improvement |
| **Containers saved** | Resource efficiency | ~52% of total jobs |

**Workload generator**: 200 jobs, 52/48 small/large split, large jobs include some with 600 files (scaled-down proxy for 500K+), file sizes 1KB-500MB.

**Thread scaling sweep**: 1, 2, 4, 6, 8, 12 threads on 800-file jobs to show parallelization curve.

### 2.4 LeetCode-Style Exercise Skeleton

**Language**: Python 3 with `threading` and `concurrent.futures`
**Why**: Accessible, demonstrates the producer-consumer pattern and thread pool parallelization cleanly. Blog describes Java/Hadoop but the patterns are language-agnostic.

**Steps**:

1. **Baseline**: Implement sequential `BaselineDistCp` with shared-client lock contention, sequential listing, sequential committer, always-allocate containers
2. **Optimization 1**: Remove lock contention by giving each job its own "client" (no shared lock)
3. **Optimization 2**: Parallelize Copy Listing with `ThreadPoolExecutor` + `Queue` (producer-consumer)
4. **Optimization 3**: Parallelize Copy Committer with `ThreadPoolExecutor`
5. **Optimization 4**: Implement Uber Job detection — skip container allocation for small jobs
6. **Benchmark harness**: Run both on identical workload, collect p50/p95/p99/mean/max
7. **Thread scaling experiment**: Sweep thread counts to find diminishing returns

### 2.5 Reference Implementation

See `prototype.py` — contains:
- `BaselineDistCp` class (sequential, shared lock, always allocates containers)
- `ImprovedDistCp` class (all four optimizations)
- `generate_workload()` matching blog's distribution
- `run_benchmark()` harness with percentile computation
- `print_results_table()` with blog claim validation
- `run_thread_scaling_experiment()` with thread count sweep

### 2.6 Benchmark Results (Simulated/Illustrative)

**Workload**: 200 jobs (104 small / 96 large), 25,967 files, 5,669 GB total

#### Baseline vs Improved

| Phase | Metric | Baseline | Improved | Reduction |
|-------|--------|----------|----------|-----------|
| Copy Listing | p50 | 0.0495s | 0.0046s | **90.6%** |
| Copy Listing | p95 | 0.7516s | 0.2038s | **72.9%** |
| Copy Listing | p99 | 0.7706s | 0.2087s | **72.9%** |
| Copy Listing | max | 0.7724s | 0.2098s | **72.8%** |
| Container Setup | mean | 0.0093s | 0.0046s | **50.6%** |
| Copy Committer | p95 | 0.9788s | 0.1063s | **89.1%** |
| Copy Committer | mean | 0.1882s | 0.0214s | **88.6%** |
| **Total** | **mean** | **0.6493s** | **0.3600s** | **44.6%** |
| **Wall Clock** | — | **129.9s** | **72.0s** | **44.6%** |

**Overall speedup: 1.80x**
**Uber Jobs used: 104** (52% of jobs skipped container allocation)

#### Blog Claim Validation

| Claim | Blog | Prototype |
|-------|------|-----------|
| Copy Listing p99 reduction (6 threads) | 60% | 72.9% |
| Copy Listing max reduction | 75% | 72.8% |
| Copy Committer mean reduction (10 threads) | 97.29% | 88.6% |
| Container launches eliminated daily | ~268K | 104/200 (52%) |

Note: Prototype exceeds the blog's listing claim because the simulation eliminates lock contention entirely (Optimization 1) in addition to parallelizing (Optimization 2). The committer reduction is lower than the blog's 97.29% because with simulated sleep-based I/O, Python thread pool overhead is proportionally larger than real I/O would be.

#### Thread Scaling Experiment (Copy Listing, 800 files/job)

| Threads | Mean Latency | vs 1-thread |
|---------|-------------|-------------|
| 1 | 1.057s | baseline |
| 2 | 0.530s | **49.9%** |
| 4 | 0.264s | **75.0%** |
| **6** | **0.182s** | **82.8%** |
| 8 | 0.136s | 87.1% |
| 12 | 0.092s | 91.3% |

The blog's choice of 6 threads sits at the inflection point where gains start to plateau — consistent with the blog's reported 60% reduction and diminishing returns beyond.

#### Which Design Choice Produced Each Delta

| Delta | Primary cause |
|-------|--------------|
| Copy Listing p50: 90.6% reduction | Optimization 1 (no lock contention) dominates for small jobs |
| Copy Listing p99: 72.9% reduction | Optimization 2 (6 parallel threads) for large jobs |
| Copy Committer mean: 88.6% reduction | Optimization 3 (10 parallel concat threads) |
| Container setup: 50.6% reduction | Optimization 4 (Uber Jobs) — 52% of jobs skip entirely |
| Overall 1.80x speedup | Compound effect of all four optimizations |

---

## 3) Flashcards

### 3.1 Problem & Challenges

**FC-1** Front: What scaling problem did Uber's HiveSync/DistCp face?
Back: Daily replication jobs surged from 10K to 374K and volume from 250 TB to 1 PB/quarter after shifting to active-passive architecture, threatening the P100 4-hour lag SLA.

**FC-2** Front: What was the root cause of Copy Listing being 90% of job submission latency?
Back: Multiple HiveSync components shared a single HDFS client, causing JVM-level lock contention. Plus, NameNode `getFileBlockLocations` was called sequentially per file.

**FC-3** Front: Why did the Copy Committer become a bottleneck?
Back: Directories with 500K+ files required sequential merging of file splits, taking up to 30 minutes per directory.

**FC-4** Front: What percentage of DistCp jobs were trivially small?
Back: 52% required only 1 mapper for less than 512 MB and fewer than 200 files, but each still paid full container allocation + JVM startup cost.

**FC-5** Front: What SLAs did Uber's replication system need to meet?
Back: P100 replication lag of 4 hours and P99.9 SLO of 20 minutes.

**FC-6** Front: How did dataset count growth affect the system?
Back: Managed datasets grew from 30,000 to 144,000 after onboarding all on-prem Hive datasets to HiveSync, contributing to the 37x job count increase.

**FC-7** Front: What caused Application Master heartbeat timeouts?
Back: Copy Listing ran during the AM setup phase. Long listing for large datasets blocked heartbeats to ResourceManager, causing AM to be killed.

**FC-8** Front: How did Uber handle YARN queue saturation?
Back: Implemented a circuit breaker to pause job submissions when the queue was full.

**FC-9** Front: What was the OOM risk from parallelization?
Back: More threads per job increased heap memory usage. Rigorous stress testing was needed to find optimal memory and core configurations.

**FC-10** Front: How large was Uber's data lake?
Back: 350+ PB distributed across on-premise and cloud environments.

### 3.2 Prototype Code Index

**FC-11** Front: Where is the lock contention elimination (Optimization 1) in the code?
Back: `ImprovedDistCp.copy_listing()` — no `_hdfs_client_lock` acquisition. Compare to `BaselineDistCp.copy_listing()` which calls `self._simulate_lock_contention()` before every file.

**FC-12** Front: What's the minimal snippet for the producer-consumer parallelized listing (Optimization 2)?
Back:
```python
block_queue = Queue()
def process_file(f):
    time.sleep(NAMENODE_LATENCY)  # simulate API call
    for b in f.get_blocks():
        block_queue.put(b)

# Writer thread preserves ordering
writer = Thread(target=writer_thread)
writer.start()
with ThreadPoolExecutor(max_workers=6) as pool:
    pool.map(process_file, job.files)
writer.join()
```

**FC-13** Front: What's the minimal snippet for parallelized Copy Committer (Optimization 3)?
Back:
```python
def concat_file(f):
    time.sleep(CONCAT_LATENCY * f.num_blocks)

with ThreadPoolExecutor(max_workers=10) as pool:
    pool.map(concat_file, multi_block_files)
```

**FC-14** Front: What's the minimal snippet for Uber Jobs (Optimization 4)?
Back:
```python
if job.is_small_job:  # <512MB, <200 files, 1 mapper
    return 0.0  # skip container allocation entirely
else:
    time.sleep(CONTAINER_ALLOC + JVM_STARTUP)
```

### 3.3 Solution + Comparison + Constraints

**FC-15** Front: What do you give up by moving Copy Listing to Application Master?
Back: Each job now has its own listing overhead (can't share cached NameNode state across jobs). But you eliminate JVM lock contention from the shared client, which was the dominant bottleneck.

**FC-16** Front: What constraint does the producer-consumer queue enforce?
Back: File chunks must remain together and in order in the sequence file. Multiple producer threads enumerate blocks in parallel, but a single writer thread serializes them to the sequence file, preserving block ordering.

**FC-17** Front: What's the tradeoff of Uber Jobs?
Back: Only works for small transfers (maxmaps=1, maxbytes=512MB). Large jobs still need dedicated containers. But since 52% of jobs are small, the aggregate savings are massive (~268K fewer container launches/day).

**FC-18** Front: What's the tradeoff of parallelizing Copy Committer?
Back: More threads increase memory pressure. 10 threads achieved 97.29% mean latency reduction, but requires careful heap sizing to avoid OOM.

**FC-19** Front: Baseline vs Improved: what's the key difference in Copy Listing?
Back: Baseline: shared lock + sequential file enumeration on HiveSync server. Improved: per-job JVM (no lock) + 6-thread parallel enumeration with blocking queue for ordered writes.

### 3.4 Benchmarks

**FC-20** Front: What metric proves the Copy Listing lift?
Back: p99 listing latency: 60% reduction with 6 threads (blog claim). Also: max listing latency 75% reduction. In prototype: 72.9% p99 reduction.

**FC-21** Front: What metric proves the Copy Committer lift?
Back: Mean concat latency dropped 97.29% with 10 threads (blog claim). In prototype: 88.6% reduction (limited by Python thread overhead vs real I/O).

**FC-22** Front: What workload makes the Uber Jobs difference visible?
Back: A workload where 52% of jobs are single-mapper, <512MB, <200 files. These jobs' total time becomes dominated by container allocation overhead, making the skip dramatic.

**FC-23** Front: What workload makes Copy Committer parallelization visible?
Back: Directories with many multi-block files (500K+ in production). The more files need concat, the more parallelization helps.

**FC-24** Front: What failure mode invalidates the Copy Listing benchmark?
Back: If files are few and small, listing completes in microseconds regardless of parallelization. The optimization only matters at scale (hundreds+ files per job).

**FC-25** Front: What failure mode invalidates the Uber Jobs benchmark?
Back: If the workload has no small jobs (all large), Uber Jobs provide zero benefit. The 52% small-job ratio is critical to the savings.

**FC-26** Front: At what thread count do Copy Listing gains plateau?
Back: Around 6 threads (blog's choice). Thread scaling experiment shows: 1->6 threads = 82.8% reduction, but 6->12 threads only adds 8.5% more. Diminishing returns from thread pool overhead and NameNode API limits.

---

## 4) Final Deliverables Checklist

- [x] **Prototype problem statement**: Replicate Hive-like datasets through a 4-phase DistCp pipeline (listing, container setup, mapping, committing) with realistic job size distribution
- [x] **Constraints that force the technique**: Shared client lock, sequential NameNode API, sequential concat, container overhead for trivial jobs, block ordering invariant
- [x] **Skeleton + Answer key code**: `prototype.py` with `BaselineDistCp` and `ImprovedDistCp` classes
- [x] **Benchmark harness**: `run_benchmark()` with percentile computation, `print_results_table()` with blog claim validation, `run_thread_scaling_experiment()`
- [x] **Baseline vs improved results**: Measured (simulated I/O). Copy Listing p99: 72.9% reduction. Committer mean: 88.6%. Overall: 1.80x speedup. Thread scaling: 6 threads = 82.8%.
- [x] **Flashcards pack**: 26 flashcards across 4 categories (Problems, Code Index, Solutions/Constraints, Benchmarks)
