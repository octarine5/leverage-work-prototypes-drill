"""
Simulation of Uber's OpenSearch vector tuning story (illustrative, not a real cluster).

Focus areas:
- Ingestion CPU vs I/O amplification from refresh/flush/merge settings and index build threads.
- Query P99 under shard/node parallelism, replicas, K, memory-fit cliff, and CSS saturation effect.
Formulas are simplified but preserve the qualitative behaviors described in the blog.
"""

from dataclasses import dataclass
from typing import Dict, List, Tuple


@dataclass
class IndexConfig:
    refresh_interval: int  # -1 means disabled
    flush_threshold_mb: int
    flush_sync_seconds: int
    seg_init_mb: int
    segments_per_tier: int
    max_merge_at_once: int
    disable_source: bool
    disable_doc_values: bool
    index_thread_qty: int


@dataclass
class ClusterConfig:
    nodes: int
    shards: int
    replicas: int
    K: int
    css_enabled: bool
    knn_graph_fits_memory: bool


def simulate_ingestion(docs: int, vec_dim: int, spark_partitions: int, cfg: IndexConfig) -> Dict[str, float]:
    """Return ingest seconds, I/O amplification factor, and storage size factor."""
    cpu_units = docs * vec_dim
    parallel = max(1, spark_partitions) * max(1, cfg.index_thread_qty)

    # Refresh/flush/merge penalties: frequent refresh + small segments amplify I/O.
    refresh_pen = 2.0 if cfg.refresh_interval != -1 else 1.0
    flush_pen = 2.0 if cfg.flush_threshold_mb < 700 else 1.2
    seg_pen = 1.8 if cfg.seg_init_mb <= 1 else 1.1  # models 1 MB → 10 MB segment init
    merge_pen = 1.5 if (cfg.segments_per_tier <= 10 and cfg.max_merge_at_once <= 10) else 1.1
    io_amp = refresh_pen * flush_pen * seg_pen * merge_pen

    # Storage shrink from disabling _source and doc_values (11TB → 4TB ratio in the post).
    size_factor = 0.36 if (cfg.disable_source and cfg.disable_doc_values) else 1.0

    # Scale units to seconds (arbitrary but consistent).
    cpu_time_s = (cpu_units / parallel) / 2e7
    io_time_s = cpu_time_s * (io_amp - 1.0)

    return {
        "ingest_s": cpu_time_s + io_time_s,
        "io_amp": io_amp,
        "size_factor": size_factor,
    }


def simulate_query(qps: int, cfg: ClusterConfig) -> Dict[str, float]:
    """Return P99 ms and saturated QPS based on shard/replica/K/memory knobs."""
    if not cfg.knn_graph_fits_memory:
        return {"p99_ms": 20000.0, "sat_qps": 500.0}  # disk I/O cliff: tens of seconds

    if cfg.shards <= cfg.nodes:
        parallel_gain = cfg.shards / cfg.nodes
        overhead = 1.0
    else:
        parallel_gain = 1.0
        overhead = 1.0 + 0.03 * (cfg.shards - cfg.nodes)

    replica_gain = 1.0 / (1.0 + 0.12 * cfg.replicas)  # replicas smooth the slowest-node tail
    k_pen = 1.0 + 0.002 * max(0, cfg.K - 50)  # higher K increases latency slightly

    sat_qps = 10000.0
    if cfg.css_enabled:
        sat_qps = 7000.0  # CSS in this case consumed more CPU without P99 gain at 2K QPS

    base_p99 = 250.0  # initial P99 reported at 2K QPS
    p99 = base_p99 * overhead * k_pen * replica_gain * (1.0 / max(0.5, parallel_gain))

    return {"p99_ms": p99, "sat_qps": sat_qps}


def baseline_and_tuned_cases() -> List[Tuple[str, Dict[str, float], Dict[str, float]]]:
    """Return named baseline and tuned runs for table printing."""
    docs = 10_000_000  # scaled down from 1.5B for local experimentation
    vec_dim = 400
    qps = 2000

    baseline_idx = IndexConfig(
        refresh_interval=1,
        flush_threshold_mb=518,
        flush_sync_seconds=0,
        seg_init_mb=1,
        segments_per_tier=10,
        max_merge_at_once=10,
        disable_source=False,
        disable_doc_values=False,
        index_thread_qty=1,
    )
    tuned_idx = IndexConfig(
        refresh_interval=-1,
        flush_threshold_mb=1024,
        flush_sync_seconds=120,
        seg_init_mb=10,
        segments_per_tier=15,
        max_merge_at_once=15,
        disable_source=True,
        disable_doc_values=True,
        index_thread_qty=8,
    )

    base_ing = simulate_ingestion(docs, vec_dim, spark_partitions=200, cfg=baseline_idx)
    tuned_ing = simulate_ingestion(docs, vec_dim, spark_partitions=400, cfg=tuned_idx)

    base_q = simulate_query(
        qps,
        ClusterConfig(
            nodes=100,
            shards=50,
            replicas=0,
            K=50,
            css_enabled=False,
            knn_graph_fits_memory=True,
        ),
    )
    tuned_q = simulate_query(
        qps,
        ClusterConfig(
            nodes=100,
            shards=100,
            replicas=2,
            K=100,
            css_enabled=False,
            knn_graph_fits_memory=True,
        ),
    )

    tuned_css_q = simulate_query(
        qps,
        ClusterConfig(
            nodes=100,
            shards=100,
            replicas=2,
            K=100,
            css_enabled=True,
            knn_graph_fits_memory=True,
        ),
    )

    no_mem_fit_q = simulate_query(
        qps,
        ClusterConfig(
            nodes=100,
            shards=100,
            replicas=2,
            K=100,
            css_enabled=False,
            knn_graph_fits_memory=False,
        ),
    )

    return [
        ("BASE", base_ing, base_q),
        ("TUNED", tuned_ing, tuned_q),
        ("TUNED+CSS", tuned_ing, tuned_css_q),
        ("NO-MEM-FIT", tuned_ing, no_mem_fit_q),
    ]


def run_benchmark_grid() -> None:
    """Print comparison table for baseline and tuned configs."""
    print("\n=== Uber OpenSearch Vector Search Tuning (Simulation) ===")
    print(f"{'Mode':<12} {'Ingest(s)':>10} {'I/O amp':>8} {'SizeFac':>8} {'P99(ms)':>10} {'SatQPS':>8}")

    for name, ing, qry in baseline_and_tuned_cases():
        print(
            f"{name:<12} "
            f"{ing['ingest_s']:>10.2f} "
            f"{ing['io_amp']:>8.2f} "
            f"{ing['size_factor']:>8.2f} "
            f"{qry['p99_ms']:>10.1f} "
            f"{qry['sat_qps']:>8.0f}"
        )

    print("\nPost-reported (real) outcome anchors:")
    print("- Ingestion: 12h → 2.5h")
    print("- Query P99: 250ms → <120ms")
    print("- Index size: 11TB → 4TB (disable _source + doc_values)")


def main() -> None:
    run_benchmark_grid()


if __name__ == "__main__":
    main()
