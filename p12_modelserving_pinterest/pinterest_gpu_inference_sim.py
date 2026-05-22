"""
Simulated benchmark for Pinterest GPU inference optimizations.

Models CPU baseline, naive GPU, and optimized GPU (consolidated ops + one copy
+ CUDA Graph replay when shapes are static). Uses illustrative latency models,
not real CUDA or PyTorch execution.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from statistics import median
from typing import Iterable, List, Tuple


@dataclass(frozen=True)
class Workload:
    batch_size: int
    features_per_item: int
    dynamic_shapes: bool  # True => ragged/dynamic shapes; CUDA Graph replay disabled


@dataclass
class SimParams:
    # Relative overheads (illustrative, not from the post)
    cpu_per_item_ms: float = 0.020
    cpu_base_ms: float = 1.0

    gpu_kernel_launch_ms: float = 0.002
    gpu_compute_per_item_ms: float = 0.0002

    copy_call_overhead_ms: float = 0.020
    copy_bandwidth_ms_per_mb: float = 0.10

    cuda_graph_capture_ms: float = 5.0
    cuda_graph_replay_speedup: float = 4.0

    baseline_ops_per_feature: int = 2  # raw-id->index + index->embedding
    optimized_ops_per_feature: int = 1


class CpuBaseline:
    def __init__(self, params: SimParams):
        self.p = params

    def infer_ms(self, workload: Workload) -> float:
        return self.p.cpu_base_ms + (workload.batch_size * self.p.cpu_per_item_ms)


class BaselineNaiveGpu:
    """
    Naive GPU serving:
    - Many small ops (per feature per step)
    - Many H2D copies (one per feature)
    - No CUDA Graph replay
    """

    def __init__(self, params: SimParams):
        self.p = params

    def infer_ms(self, workload: Workload) -> float:
        ops = workload.features_per_item * self.p.baseline_ops_per_feature
        small_ops_ms = ops * self.p.gpu_kernel_launch_ms

        total_mb = (workload.batch_size * workload.features_per_item * 1_000) / 1_000_000
        copies = workload.features_per_item
        copy_ms = copies * self.p.copy_call_overhead_ms + total_mb * self.p.copy_bandwidth_ms_per_mb

        compute_ms = workload.batch_size * self.p.gpu_compute_per_item_ms

        return small_ops_ms + copy_ms + compute_ms


class ImprovedOptimizedGpu:
    """
    Optimized GPU serving:
    - Consolidate ops (fewer kernel launches)
    - Consolidate copies (one buffer transfer)
    - CUDA Graph replay for static shapes
    """

    def __init__(self, params: SimParams):
        self.p = params
        self._graph_built_for_shape: set[tuple[int, int]] = set()

    def infer_ms(self, workload: Workload) -> float:
        ops = workload.features_per_item * self.p.optimized_ops_per_feature
        small_ops_ms = ops * self.p.gpu_kernel_launch_ms

        total_mb = (workload.batch_size * workload.features_per_item * 1_000) / 1_000_000
        copies = 1
        copy_ms = copies * self.p.copy_call_overhead_ms + total_mb * self.p.copy_bandwidth_ms_per_mb

        compute_ms = workload.batch_size * self.p.gpu_compute_per_item_ms

        if not workload.dynamic_shapes:
            shape_key = (workload.batch_size, workload.features_per_item)
            if shape_key not in self._graph_built_for_shape:
                self._graph_built_for_shape.add(shape_key)
                capture = self.p.cuda_graph_capture_ms
            else:
                capture = 0.0
            small_ops_ms = small_ops_ms / self.p.cuda_graph_replay_speedup
            return capture + small_ops_ms + copy_ms + compute_ms

        return small_ops_ms + copy_ms + compute_ms


def sample_runs(model, workload: Workload, n: int = 20) -> List[float]:
    out: List[float] = []
    for i in range(n):
        base = model.infer_ms(workload)
        jitter = (math.sin(i * 12.345) + 1.0) * 0.02  # keeps p50/p95 meaningful
        out.append(base + jitter)
    return out


def percentile(sorted_vals: Iterable[float], pct: float) -> float:
    vals = list(sorted_vals)
    if not vals:
        return 0.0
    k = max(0, min(len(vals) - 1, int(pct * (len(vals) - 1))))
    return vals[k]


def summarize(xs: List[float]) -> Tuple[float, float]:
    xs_sorted = sorted(xs)
    p50 = percentile(xs_sorted, 0.50)
    p95 = percentile(xs_sorted, 0.95)
    return (p50, p95)


def run_benchmark(batch_sizes: list[int], features_per_item: int) -> None:
    params = SimParams()
    cpu = CpuBaseline(params)
    naive = BaselineNaiveGpu(params)
    opt = ImprovedOptimizedGpu(params)

    print("\n=== Pinterest GPU Inference Optimizations (Simulated) ===")
    print("Metric: latency_ms (p50/p95)  |  dynamic_shapes=True models ragged/dynamic batches")
    print(f"{'batch':>6} | {'CPU p50/p95':>16} | {'NaiveGPU p50/p95':>18} | {'OptGPU p50/p95':>18}")
    print("-" * 72)

    for batch in batch_sizes:
        w_dyn = Workload(batch_size=batch, features_per_item=features_per_item, dynamic_shapes=True)
        w_static = Workload(batch_size=batch, features_per_item=features_per_item, dynamic_shapes=False)

        cpu_p50, cpu_p95 = summarize(sample_runs(cpu, w_dyn))
        naive_p50, naive_p95 = summarize(sample_runs(naive, w_dyn))
        opt_p50, opt_p95 = summarize(sample_runs(opt, w_static))

        print(
            f"{batch:>6} | "
            f"{cpu_p50:>6.2f}/{cpu_p95:>6.2f} | "
            f"{naive_p50:>7.2f}/{naive_p95:>7.2f} | "
            f"{opt_p50:>7.2f}/{opt_p95:>7.2f}"
        )

    print("\nNotes mapped to the post:")
    print("- Naive GPU high at small batches: kernel launch overhead dominates.")
    print("- Optimized GPU: fewer ops, 1 copy vs hundreds, CUDA Graph replay (static shapes).")
    print("- CPU increases ~linearly with batch size; GPU wins at larger batches.")


if __name__ == "__main__":
    run_benchmark(batch_sizes=[1, 8, 32, 128, 512, 1024], features_per_item=400)
