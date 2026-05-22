#!/usr/bin/env python3
"""
Uber Data Replication Scaling Prototype
========================================
Simulates Uber's HiveSync/DistCp optimizations for data replication at scale.

Blog: "How Uber Scaled Data Replication to Move Petabytes Every Day"

This prototype demonstrates four key optimizations:
1. Moving Copy Listing from shared server to per-job Application Master (reduces lock contention)
2. Parallelizing Copy Listing (multi-threaded file block location lookups)
3. Parallelizing Copy Committer (multi-threaded file merge/concat)
4. Uber Jobs for small transfers (skip container allocation for tiny jobs)

Each optimization is benchmarked against its baseline to show the improvement.
"""

import time
import random
import threading
import statistics
import concurrent.futures
from queue import Queue
from dataclasses import dataclass, field
from typing import List, Dict, Tuple
from collections import defaultdict


# ============================================================================
# DATA MODEL (mirrors DistCp concepts from the post)
# ============================================================================

@dataclass
class FileBlock:
    """A chunk of a file to be replicated. DistCp splits large files into blocks."""
    file_id: str
    block_index: int
    size_bytes: int
    source_path: str


@dataclass
class ReplicationFile:
    """A file to be replicated, with metadata about its blocks."""
    file_id: str
    path: str
    size_bytes: int
    num_blocks: int  # number of chunks for DistCp

    def get_blocks(self) -> List[FileBlock]:
        block_size = self.size_bytes // max(self.num_blocks, 1)
        return [
            FileBlock(
                file_id=self.file_id,
                block_index=i,
                source_path=self.path,
                size_bytes=block_size,
            )
            for i in range(self.num_blocks)
        ]


@dataclass
class ReplicationJob:
    """A DistCp replication job. Mirrors HiveSync's job model."""
    job_id: str
    files: List[ReplicationFile]
    total_size_bytes: int = 0
    num_mappers: int = 1

    def __post_init__(self):
        self.total_size_bytes = sum(f.size_bytes for f in self.files)
        # Blog: 52% of jobs need only 1 mapper for <512MB and <200 files
        if self.total_size_bytes < 512 * 1024 * 1024 and len(self.files) < 200:
            self.num_mappers = 1
        else:
            self.num_mappers = max(1, self.total_size_bytes // (256 * 1024 * 1024))

    @property
    def is_small_job(self) -> bool:
        """Blog: ~52% of jobs are single-mapper, <512MB, <200 files."""
        return self.num_mappers == 1 and self.total_size_bytes < 512 * 1024 * 1024 and len(self.files) < 200


# ============================================================================
# SIMULATED INFRASTRUCTURE COSTS (time in seconds, scaled down)
# ============================================================================

# Blog: Copy Listing = "90% of job submission latency"
# Latencies scaled down 10x for fast benchmark execution; ratios preserved.
NAMENODE_GETFILEBLOCKLOCATIONS_LATENCY = 0.0002   # per-file API call
HDFS_CLIENT_LOCK_CONTENTION_PENALTY = 0.0005      # JVM lock contention per operation
CONTAINER_ALLOCATION_LATENCY = 0.005              # YARN container setup
JVM_STARTUP_LATENCY = 0.003                       # JVM startup in new container
FILE_COPY_LATENCY_PER_MB = 0.00001                # actual data copy (fast)
FILE_CONCAT_LATENCY = 0.0003                      # per-file merge/concat
SEQUENCE_FILE_WRITE_LATENCY = 0.00005             # writing to sequence file


# ============================================================================
# WORKLOAD GENERATOR
# ============================================================================

def generate_workload(
    num_jobs: int = 200,
    small_job_ratio: float = 0.52,  # Blog: "approximately 52% of Distcp jobs"
    large_dir_file_count: int = 600,  # Blog: "directories with over 500,000 files" (scaled)
    seed: int = 42,
) -> List[ReplicationJob]:
    """
    Generate a realistic workload matching the blog's distribution:
    - 52% small jobs (1 mapper, <512MB, <200 files)
    - Remaining jobs range from medium to large
    - Some directories have very high file counts (triggers concat bottleneck)
    """
    rng = random.Random(seed)
    jobs = []
    num_small = int(num_jobs * small_job_ratio)

    for i in range(num_jobs):
        if i < num_small:
            # Small job: <512MB, <200 files
            num_files = rng.randint(1, 50)
            files = [
                ReplicationFile(
                    file_id=f"job{i}_file{j}",
                    path=f"/data/table_{i}/part_{j}.parquet",
                    size_bytes=rng.randint(1024, 10 * 1024 * 1024),  # 1KB - 10MB
                    num_blocks=1,
                )
                for j in range(num_files)
            ]
        else:
            # Large job: potentially many files, large sizes
            if rng.random() < 0.15:
                # Blog: directories with 500K+ files (scaled down)
                num_files = large_dir_file_count
            else:
                num_files = rng.randint(50, 300)
            files = [
                ReplicationFile(
                    file_id=f"job{i}_file{j}",
                    path=f"/data/table_{i}/part_{j}.parquet",
                    size_bytes=rng.randint(1 * 1024 * 1024, 500 * 1024 * 1024),  # 1MB - 500MB
                    num_blocks=rng.randint(1, 8),
                )
                for j in range(num_files)
            ]
        jobs.append(ReplicationJob(job_id=f"job_{i}", files=files))

    return jobs


# ============================================================================
# BASELINE IMPLEMENTATION (Before optimizations)
# ============================================================================

class BaselineDistCp:
    """
    Baseline DistCp replication: sequential, shared-client, no uber jobs.
    Mirrors pre-optimization HiveSync architecture.
    """

    def __init__(self):
        # Blog: "Multiple HiveSync components shared a single HDFS client"
        self._hdfs_client_lock = threading.Lock()
        self.metrics: Dict[str, List[float]] = defaultdict(list)

    def _simulate_lock_contention(self):
        """Blog: JVM-level lock contention from shared HDFS client."""
        with self._hdfs_client_lock:
            time.sleep(HDFS_CLIENT_LOCK_CONTENTION_PENALTY)

    def copy_listing(self, job: ReplicationJob) -> List[FileBlock]:
        """
        BASELINE Copy Listing: sequential, runs on HiveSync server with shared client.
        Blog: "Copy Listing accounted for 90% of the job submission latency."
        Blog: "main thread sequentially called namenode's getFileBlockLocations API"
        """
        start = time.perf_counter()
        all_blocks = []

        for f in job.files:
            # Simulate shared HDFS client lock contention
            self._simulate_lock_contention()
            # Sequential namenode API call per file
            time.sleep(NAMENODE_GETFILEBLOCKLOCATIONS_LATENCY)
            blocks = f.get_blocks()
            all_blocks.extend(blocks)
            # Write to sequence file (sequential)
            for _ in blocks:
                time.sleep(SEQUENCE_FILE_WRITE_LATENCY)

        elapsed = time.perf_counter() - start
        self.metrics["copy_listing_latency"].append(elapsed)
        return all_blocks

    def copy_mapper(self, blocks: List[FileBlock]) -> float:
        """Simulate actual data copy via mappers."""
        start = time.perf_counter()
        total_mb = sum(b.size_bytes for b in blocks) / (1024 * 1024)
        time.sleep(total_mb * FILE_COPY_LATENCY_PER_MB)
        return time.perf_counter() - start

    def copy_committer(self, job: ReplicationJob) -> float:
        """
        BASELINE Copy Committer: sequential file merge.
        Blog: "For directories with over 500,000 files, sequential merging
        of file splits took up to 30 minutes."
        """
        start = time.perf_counter()
        for f in job.files:
            if f.num_blocks > 1:
                # Sequential concat of blocks
                time.sleep(FILE_CONCAT_LATENCY * f.num_blocks)
        elapsed = time.perf_counter() - start
        self.metrics["copy_committer_latency"].append(elapsed)
        return elapsed

    def allocate_container(self) -> float:
        """
        BASELINE: Always allocates a new YARN container + JVM.
        Blog: "Significant time was spent on environment setup
        (container allocation and JVM startup)"
        """
        start = time.perf_counter()
        time.sleep(CONTAINER_ALLOCATION_LATENCY + JVM_STARTUP_LATENCY)
        return time.perf_counter() - start

    def run_job(self, job: ReplicationJob) -> Dict[str, float]:
        """Execute a full replication job using baseline approach."""
        timings = {}

        # Phase 1: Copy Listing (on shared server)
        blocks = self.copy_listing(job)
        timings["copy_listing"] = self.metrics["copy_listing_latency"][-1]

        # Phase 2: Container allocation (always, even for tiny jobs)
        timings["container_setup"] = self.allocate_container()

        # Phase 3: Copy Mapper
        timings["copy_mapper"] = self.copy_mapper(blocks)

        # Phase 4: Copy Committer (sequential)
        timings["copy_committer"] = self.copy_committer(job)

        timings["total"] = sum(timings.values())
        return timings


# ============================================================================
# IMPROVED IMPLEMENTATION (All four optimizations from the blog)
# ============================================================================

class ImprovedDistCp:
    """
    Improved DistCp with all four optimizations from the blog:
    1. Copy Listing moved to Application Master (no shared client lock)
    2. Parallelized Copy Listing (multi-threaded block location lookups)
    3. Parallelized Copy Committer (multi-threaded file concat)
    4. Uber Jobs for small transfers (skip container allocation)
    """

    def __init__(self, listing_threads: int = 6, committer_threads: int = 10):
        # Blog: "Using 6 threads" for listing, "10 threads" for committer
        self.listing_threads = listing_threads
        self.committer_threads = committer_threads
        self.metrics: Dict[str, List[float]] = defaultdict(list)
        self.uber_jobs_count = 0
        self.containers_saved = 0

    def copy_listing(self, job: ReplicationJob) -> List[FileBlock]:
        """
        OPTIMIZED Copy Listing:
        - Optimization 1: Runs in Application Master's own JVM, NOT on shared server.
          Blog: "Moved these resource-intensive tasks from HiveSync server to
          individual job's Application Master container"
          -> No lock contention penalty.

        - Optimization 2: Parallelized with producer threads + single writer thread.
          Blog: "Assigned separate threads to create splits for each file,
          adding them to a blocking queue while a separate writer thread
          sequentially wrote blocks to the sequence file."
        """
        start = time.perf_counter()
        block_queue: Queue = Queue()
        all_blocks: List[FileBlock] = []

        def process_file(f: ReplicationFile):
            """Each thread handles one file's block location lookup."""
            # NO lock contention penalty (Optimization 1: own JVM)
            time.sleep(NAMENODE_GETFILEBLOCKLOCATIONS_LATENCY)
            blocks = f.get_blocks()
            for b in blocks:
                block_queue.put(b)
            return blocks

        def writer_thread():
            """
            Blog: "a separate writer thread sequentially wrote blocks to
            the sequence file. This preserved the requirement that file
            chunks remain together and in order."
            """
            processed = 0
            total_blocks = sum(f.num_blocks for f in job.files)
            while processed < total_blocks:
                block = block_queue.get()
                time.sleep(SEQUENCE_FILE_WRITE_LATENCY)
                all_blocks.append(block)
                processed += 1

        # Start writer thread
        writer = threading.Thread(target=writer_thread)
        writer.start()

        # Blog: "Using 6 threads achieved 60% reduction in p99 average Distcp listing latency"
        with concurrent.futures.ThreadPoolExecutor(max_workers=self.listing_threads) as pool:
            pool.map(process_file, job.files)

        writer.join()

        elapsed = time.perf_counter() - start
        self.metrics["copy_listing_latency"].append(elapsed)
        return all_blocks

    def copy_mapper(self, blocks: List[FileBlock]) -> float:
        """Simulate actual data copy (same as baseline - optimization is elsewhere)."""
        start = time.perf_counter()
        total_mb = sum(b.size_bytes for b in blocks) / (1024 * 1024)
        time.sleep(total_mb * FILE_COPY_LATENCY_PER_MB)
        return time.perf_counter() - start

    def copy_committer(self, job: ReplicationJob) -> float:
        """
        OPTIMIZED Copy Committer (Optimization 3):
        Blog: "Parallelized file concatenation with each thread responsible
        for merging one file at a time"
        Blog: "Mean concat latency dropped by 97.29% using 10 threads."
        """
        start = time.perf_counter()
        multi_block_files = [f for f in job.files if f.num_blocks > 1]

        def concat_file(f: ReplicationFile):
            time.sleep(FILE_CONCAT_LATENCY * f.num_blocks)

        # Blog: "10 threads" for committer
        with concurrent.futures.ThreadPoolExecutor(max_workers=self.committer_threads) as pool:
            pool.map(concat_file, multi_block_files)

        elapsed = time.perf_counter() - start
        self.metrics["copy_committer_latency"].append(elapsed)
        return elapsed

    def allocate_container(self, job: ReplicationJob) -> float:
        """
        OPTIMIZED: Uber Jobs (Optimization 4) skip container allocation for small jobs.
        Blog: "Leveraged Hadoop's Uber jobs feature, executing Copy Mapper tasks
        directly within the Application Master's JVM instead of allocating
        separate containers."
        Blog config: ubertask.maxmaps=1, ubertask.maxbytes=512MB
        """
        if job.is_small_job:
            # Uber Job: run in Application Master's JVM, no new container
            self.uber_jobs_count += 1
            self.containers_saved += 1
            return 0.0  # No container allocation or JVM startup
        else:
            start = time.perf_counter()
            time.sleep(CONTAINER_ALLOCATION_LATENCY + JVM_STARTUP_LATENCY)
            return time.perf_counter() - start

    def run_job(self, job: ReplicationJob) -> Dict[str, float]:
        """Execute a full replication job using all four optimizations."""
        timings = {}

        # Phase 1: Copy Listing (in Application Master, parallelized)
        blocks = self.copy_listing(job)
        timings["copy_listing"] = self.metrics["copy_listing_latency"][-1]

        # Phase 2: Container allocation (skipped for uber jobs)
        timings["container_setup"] = self.allocate_container(job)

        # Phase 3: Copy Mapper
        timings["copy_mapper"] = self.copy_mapper(blocks)

        # Phase 4: Copy Committer (parallelized)
        timings["copy_committer"] = self.copy_committer(job)

        timings["total"] = sum(timings.values())
        return timings


# ============================================================================
# BENCHMARK HARNESS
# ============================================================================

def compute_percentiles(values: List[float]) -> Dict[str, float]:
    if not values:
        return {"p50": 0, "p95": 0, "p99": 0, "mean": 0, "max": 0}
    sorted_vals = sorted(values)
    n = len(sorted_vals)
    return {
        "p50": sorted_vals[int(n * 0.50)],
        "p95": sorted_vals[int(n * 0.95)] if n > 1 else sorted_vals[0],
        "p99": sorted_vals[int(n * 0.99)] if n > 1 else sorted_vals[0],
        "mean": statistics.mean(sorted_vals),
        "max": max(sorted_vals),
    }


def run_benchmark(
    num_jobs: int = 200,
    listing_threads: int = 6,
    committer_threads: int = 10,
) -> Dict:
    """
    Run baseline vs improved on the same workload.
    Returns structured results for comparison.
    """
    print(f"\n{'='*70}")
    print(f"BENCHMARK: {num_jobs} replication jobs")
    print(f"  Listing threads: {listing_threads}, Committer threads: {committer_threads}")
    print(f"{'='*70}\n")

    workload = generate_workload(num_jobs=num_jobs)
    small_count = sum(1 for j in workload if j.is_small_job)
    large_count = num_jobs - small_count
    print(f"Workload: {small_count} small jobs ({small_count/num_jobs*100:.0f}%), "
          f"{large_count} large jobs ({large_count/num_jobs*100:.0f}%)")
    print(f"Total files: {sum(len(j.files) for j in workload):,}")
    total_bytes = sum(j.total_size_bytes for j in workload)
    print(f"Total data: {total_bytes / (1024**3):.2f} GB\n")

    # --- Run Baseline ---
    print("Running BASELINE (sequential, shared client, no uber jobs)...")
    baseline = BaselineDistCp()
    baseline_timings = {"copy_listing": [], "container_setup": [], "copy_mapper": [],
                        "copy_committer": [], "total": []}
    baseline_start = time.perf_counter()

    for job in workload:
        t = baseline.run_job(job)
        for k, v in t.items():
            baseline_timings[k].append(v)

    baseline_wall = time.perf_counter() - baseline_start
    print(f"  Baseline wall time: {baseline_wall:.3f}s\n")

    # --- Run Improved ---
    print("Running IMPROVED (parallel listing/committer, uber jobs, own JVM)...")
    improved = ImprovedDistCp(
        listing_threads=listing_threads,
        committer_threads=committer_threads,
    )
    improved_timings = {"copy_listing": [], "container_setup": [], "copy_mapper": [],
                        "copy_committer": [], "total": []}
    improved_start = time.perf_counter()

    for job in workload:
        t = improved.run_job(job)
        for k, v in t.items():
            improved_timings[k].append(v)

    improved_wall = time.perf_counter() - improved_start
    print(f"  Improved wall time: {improved_wall:.3f}s")
    print(f"  Uber jobs used: {improved.uber_jobs_count}")
    print(f"  Containers saved: {improved.containers_saved}\n")

    # --- Results ---
    results = {
        "baseline_wall": baseline_wall,
        "improved_wall": improved_wall,
        "speedup": baseline_wall / improved_wall if improved_wall > 0 else float('inf'),
        "phases": {},
    }

    for phase in ["copy_listing", "container_setup", "copy_committer", "total"]:
        bp = compute_percentiles(baseline_timings[phase])
        ip = compute_percentiles(improved_timings[phase])
        results["phases"][phase] = {"baseline": bp, "improved": ip}

    results["uber_jobs_count"] = improved.uber_jobs_count
    results["containers_saved"] = improved.containers_saved

    return results


def print_results_table(results: Dict):
    """Print a formatted benchmark comparison table."""
    print(f"\n{'='*70}")
    print("BENCHMARK RESULTS: BASELINE vs IMPROVED")
    print(f"{'='*70}")

    header = f"{'Phase':<20} {'Metric':<8} {'Baseline':>12} {'Improved':>12} {'Delta':>10} {'Reduction':>10}"
    print(header)
    print("-" * 72)

    for phase in ["copy_listing", "container_setup", "copy_committer", "total"]:
        bp = results["phases"][phase]["baseline"]
        ip = results["phases"][phase]["improved"]
        for metric in ["p50", "p95", "p99", "mean", "max"]:
            bv = bp[metric]
            iv = ip[metric]
            delta = bv - iv
            reduction = (delta / bv * 100) if bv > 0 else 0
            label = f"{phase}" if metric == "p50" else ""
            print(f"{label:<20} {metric:<8} {bv:>10.4f}s {iv:>10.4f}s {delta:>+9.4f}s {reduction:>8.1f}%")
        print()

    print(f"{'Wall Clock Time':<20} {'':8} {results['baseline_wall']:>10.3f}s "
          f"{results['improved_wall']:>10.3f}s "
          f"{results['baseline_wall'] - results['improved_wall']:>+9.3f}s "
          f"{(1 - results['improved_wall']/results['baseline_wall'])*100:>8.1f}%")

    print(f"\nOverall Speedup: {results['speedup']:.2f}x")
    print(f"Uber Jobs (container-free): {results['uber_jobs_count']}")
    print(f"Container Allocations Saved: {results['containers_saved']}")

    # Blog-aligned claims
    print(f"\n{'='*70}")
    print("BLOG CLAIM VALIDATION (Simulated/Illustrative)")
    print(f"{'='*70}")

    cl_base = results["phases"]["copy_listing"]["baseline"]
    cl_imp = results["phases"]["copy_listing"]["improved"]
    cl_reduction = (1 - cl_imp["p99"] / cl_base["p99"]) * 100 if cl_base["p99"] > 0 else 0
    print(f"  Copy Listing p99 reduction:   {cl_reduction:.1f}%  (Blog claims: 60% with 6 threads)")

    cl_max_reduction = (1 - cl_imp["max"] / cl_base["max"]) * 100 if cl_base["max"] > 0 else 0
    print(f"  Copy Listing max reduction:   {cl_max_reduction:.1f}%  (Blog claims: 75% max reduction)")

    cc_base = results["phases"]["copy_committer"]["baseline"]
    cc_imp = results["phases"]["copy_committer"]["improved"]
    cc_reduction = (1 - cc_imp["mean"] / cc_base["mean"]) * 100 if cc_base["mean"] > 0 else 0
    print(f"  Copy Committer mean reduction: {cc_reduction:.1f}%  (Blog claims: 97.29% with 10 threads)")

    cs_base_mean = results["phases"]["container_setup"]["baseline"]["mean"]
    cs_imp_mean = results["phases"]["container_setup"]["improved"]["mean"]
    cs_reduction = (1 - cs_imp_mean / cs_base_mean) * 100 if cs_base_mean > 0 else 0
    print(f"  Container setup reduction:    {cs_reduction:.1f}%  (Blog: eliminated ~268K daily container launches)")


def run_thread_scaling_experiment():
    """
    Sweep listing thread counts to show the parallelization curve.
    Blog: "Using 6 threads achieved 60% reduction"
    Uses larger per-file latency to make parallelization gains visible
    above thread-pool overhead.
    """
    print(f"\n{'='*70}")
    print("THREAD SCALING EXPERIMENT: Copy Listing")
    print(f"{'='*70}\n")

    # Generate jobs with many files to make parallelization visible
    rng = random.Random(99)
    workload = []
    for i in range(8):
        num_files = 800  # Large directory
        files = [
            ReplicationFile(
                file_id=f"scale_job{i}_file{j}",
                path=f"/data/scale_table_{i}/part_{j}.parquet",
                size_bytes=rng.randint(10 * 1024 * 1024, 200 * 1024 * 1024),
                num_blocks=rng.randint(2, 6),
            )
            for j in range(num_files)
        ]
        workload.append(ReplicationJob(job_id=f"scale_job_{i}", files=files))

    print(f"Using {len(workload)} large jobs ({len(workload[0].files)} files each)\n")

    # Use a higher per-file latency for this experiment so parallelism
    # is visible above Python thread pool overhead.
    import types

    thread_counts = [1, 2, 4, 6, 8, 12]
    results = []

    SCALED_FILE_LATENCY = 0.001  # 1ms per file — enough to see parallelism

    for tc in thread_counts:
        engine = ImprovedDistCp(listing_threads=tc, committer_threads=1)

        # Patch copy_listing to use higher per-file latency for this experiment
        def make_copy_listing(eng, file_lat):
            def copy_listing_scaled(job):
                start = time.perf_counter()
                block_queue: Queue = Queue()
                all_blocks: List[FileBlock] = []

                def process_file(f):
                    time.sleep(file_lat)
                    blocks = f.get_blocks()
                    for b in blocks:
                        block_queue.put(b)

                def writer_thread():
                    processed = 0
                    total_blocks = sum(f.num_blocks for f in job.files)
                    while processed < total_blocks:
                        block = block_queue.get()
                        all_blocks.append(block)
                        processed += 1

                writer = threading.Thread(target=writer_thread)
                writer.start()
                with concurrent.futures.ThreadPoolExecutor(max_workers=eng.listing_threads) as pool:
                    pool.map(process_file, job.files)
                writer.join()
                return time.perf_counter() - start
            return copy_listing_scaled

        scaled_listing = make_copy_listing(engine, SCALED_FILE_LATENCY)
        latencies = []
        for job in workload:
            latencies.append(scaled_listing(job))
        p99 = sorted(latencies)[int(len(latencies) * 0.99)] if len(latencies) > 1 else latencies[0]
        mean_lat = statistics.mean(latencies)
        results.append((tc, mean_lat, p99))

    baseline_mean = results[0][1]
    print(f"{'Threads':<10} {'Mean Latency':>14} {'p99 Latency':>14} {'vs 1-thread':>14}")
    print("-" * 55)
    for tc, mean_lat, p99 in results:
        reduction = (1 - mean_lat / baseline_mean) * 100
        print(f"{tc:<10} {mean_lat:>12.4f}s {p99:>12.4f}s {reduction:>12.1f}%")


# ============================================================================
# MAIN
# ============================================================================

if __name__ == "__main__":
    print("=" * 70)
    print("UBER DATA REPLICATION SCALING PROTOTYPE")
    print("Blog: How Uber Scaled Data Replication to Move Petabytes Every Day")
    print("=" * 70)

    # Main benchmark: baseline vs improved
    results = run_benchmark(num_jobs=200, listing_threads=6, committer_threads=10)
    print_results_table(results)

    # Thread scaling experiment
    run_thread_scaling_experiment()

    print(f"\n{'='*70}")
    print("PROTOTYPE COMPLETE")
    print("=" * 70)
