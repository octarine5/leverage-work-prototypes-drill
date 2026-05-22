"""Simulated/illustrative prototype for optimizing multimodal LLM inference on Inf2.

This harness maps directly to the optimizations described in the ByteDance + AWS
Inferentia2 post: tensor parallelism, static batching, INT8 quantization,
repeated n-grams filtering, and replica packing. It is hardware-agnostic and
intended to teach the optimization levers, not reproduce production numbers.
"""

from __future__ import annotations

import math
import random
import statistics
from dataclasses import dataclass
from typing import Dict, List, Tuple


# -----------------------------
# Data model (post-backed knobs)
# -----------------------------


@dataclass(frozen=True)
class InferenceRequest:
    sequence_length: int  # post: explored sequence lengths
    batch_hint: int  # incoming microbatch size before engine batching (assumption)


@dataclass(frozen=True)
class ModelConfig:
    precision: str  # "FP16/BF16" or "INT8" (post)
    tensor_parallel_degree: int  # post: tensor parallel sizes
    static_batching: bool  # post: static batching
    batch_size: int  # post: batch sizes
    ngram_filtering: bool  # post: repeated n-grams filtering
    replicas_per_instance: int  # post: model replication/packing
    compile_config: str  # post: compile configurations (details not provided)


@dataclass
class Metrics:
    p50_ms: float
    p95_ms: float
    p99_ms: float
    throughput_rps: float
    cost_proxy: float
    avg_latency_ms: float


# -----------------------------
# Simulator (Illustrative)
# -----------------------------
# Simple cost model assumptions:
# - Latency scales with sequence_length.
# - Tensor parallelism reduces work per accelerator with comms overhead.
# - Static batching trims scheduling overhead.
# - INT8 lowers work/memory pressure.
# - N-gram filtering reduces wasted generation.
# - Replica packing boosts throughput with mild contention.


def percentile(xs: List[float], p: float) -> float:
    xs = sorted(xs)
    if not xs:
        return float("nan")
    idx = max(0, min(len(xs) - 1, math.ceil(p / 100 * len(xs)) - 1))
    return xs[idx]


def simulate_latency_ms(cfg: ModelConfig, req: InferenceRequest, rng: random.Random) -> float:
    work = req.sequence_length

    # INT8 quantization: faster + lower memory (post) -> assume ~0.75x work
    if cfg.precision == "INT8":
        work *= 0.75

    # N-gram filtering reduces inference time (post) -> assume 10% savings
    if cfg.ngram_filtering:
        work *= 0.90

    # Tensor parallelism: distribute across accelerators (post)
    tp = max(1, cfg.tensor_parallel_degree)
    work = work / tp + 12.0 * math.log2(tp)

    # Batching effects
    b = max(1, cfg.batch_size if cfg.static_batching else req.batch_hint)
    overhead = 0.35 * b  # queue/scheduling overhead (assumption)
    if cfg.static_batching:
        overhead *= 0.75  # static batching improves latency/throughput (post)

    # Replica packing: more replicas increase throughput; add small contention
    r = max(1, cfg.replicas_per_instance)
    contention = 1.0 + 0.03 * (r - 1)

    ms = (0.06 * work + overhead) * contention
    ms *= rng.lognormvariate(0.0, 0.15)  # jitter for tail latency
    return ms


def simulate_inference(cfg: ModelConfig, reqs: List[InferenceRequest], seed: int = 7) -> Metrics:
    rng = random.Random(seed)
    lats = [simulate_latency_ms(cfg, r, rng) for r in reqs]
    avg_ms = statistics.mean(lats)

    # Throughput proxy: replicas * batch_size / avg_latency
    throughput_rps = (cfg.replicas_per_instance * cfg.batch_size) / (avg_ms / 1000.0)

    # Cost proxy: lower is better. INT8 and higher throughput reduce cost/request.
    base_hour_cost = 1.0  # normalized
    if cfg.precision == "INT8":
        base_hour_cost *= 0.9
    efficiency = throughput_rps
    cost_proxy = (base_hour_cost / max(1e-9, efficiency)) * 1000.0

    return Metrics(
        p50_ms=percentile(lats, 50),
        p95_ms=percentile(lats, 95),
        p99_ms=percentile(lats, 99),
        throughput_rps=throughput_rps,
        cost_proxy=cost_proxy,
        avg_latency_ms=avg_ms,
    )


# -----------------------------
# Baseline vs optimized configs
# -----------------------------


def baseline_config() -> ModelConfig:
    # Baseline intentionally omits the post's key optimizations.
    return ModelConfig(
        precision="FP16/BF16",
        tensor_parallel_degree=1,
        static_batching=False,
        batch_size=1,
        ngram_filtering=False,
        replicas_per_instance=1,
        compile_config="default",  # post mentions compile configs but not specifics
    )


def optimized_config() -> ModelConfig:
    # Mirrors post techniques: tensor parallelism + static batching + n-gram filter + INT8 + replica packing.
    # Values are illustrative; the post states they explored a wide range of these parameters.
    return ModelConfig(
        precision="INT8",
        tensor_parallel_degree=4,
        static_batching=True,
        batch_size=32,
        ngram_filtering=True,
        replicas_per_instance=2,
        compile_config="tuned",  # placeholder
    )


# -----------------------------
# Auto-benchmark search
# -----------------------------


def autobench(search_space: Dict[str, List], reqs: List[InferenceRequest]) -> Tuple[ModelConfig, Metrics]:
    best_cfg = None
    best_score = None
    best_metrics = None

    for precision in search_space["precision"]:
        for tp in search_space["tp"]:
            for static in search_space["static"]:
                for bs in search_space["batch"]:
                    for ng in search_space["ngram"]:
                        for rep in search_space["replicas"]:
                            cfg = ModelConfig(
                                precision=precision,
                                tensor_parallel_degree=tp,
                                static_batching=static,
                                batch_size=bs,
                                ngram_filtering=ng,
                                replicas_per_instance=rep,
                                compile_config="tuned",
                            )
                            m = simulate_inference(cfg, reqs, seed=11)

                            # Objective: meet latency + maximize throughput + minimize cost
                            # Assumption: enforce p99 < 200ms (placeholder latency requirement).
                            if m.p99_ms > 200:
                                continue

                            score = m.throughput_rps / max(1e-9, m.cost_proxy)
                            if best_score is None or score > best_score:
                                best_score = score
                                best_cfg = cfg
                                best_metrics = m

    return best_cfg, best_metrics


def print_table(b: Metrics, i: Metrics, title: str) -> None:
    print("\n" + title)
    print("| metric | baseline | improved | delta |")
    print("|---|---:|---:|---:|")
    for k in ["p50_ms", "p95_ms", "p99_ms", "avg_latency_ms", "throughput_rps", "cost_proxy"]:
        bv = getattr(b, k)
        iv = getattr(i, k)
        delta = iv - bv
        print(f"| {k} | {bv:.3f} | {iv:.3f} | {delta:+.3f} |")


def generate_workload(n: int = 5000, seed: int = 3) -> List[InferenceRequest]:
    # Synthetic distribution: 70% short, 25% medium, 5% long sequences (assumption).
    rng = random.Random(seed)
    reqs = []
    for _ in range(n):
        sl = rng.choices([256, 512, 1024], weights=[0.70, 0.25, 0.05])[0]
        bh = rng.choices([1, 2, 4, 8], weights=[0.55, 0.25, 0.15, 0.05])[0]
        reqs.append(InferenceRequest(sequence_length=sl, batch_hint=bh))
    return reqs


def main() -> None:
    reqs = generate_workload()

    base_cfg = baseline_config()
    opt_cfg = optimized_config()

    baseline = simulate_inference(base_cfg, reqs, seed=7)
    improved = simulate_inference(opt_cfg, reqs, seed=7)
    print_table(baseline, improved, "=== Baseline vs Optimized (Simulated/Illustrative) ===")

    space = {
        "precision": ["FP16/BF16", "INT8"],
        "tp": [1, 2, 4, 8],
        "static": [False, True],
        "batch": [1, 8, 16, 32, 64],
        "ngram": [False, True],
        "replicas": [1, 2, 3, 4],
    }
    best_cfg, best_metrics = autobench(space, reqs)
    print("\n=== AutoBench Best Config (Simulated/Illustrative) ===")
    print(best_cfg)
    print(best_metrics)


if __name__ == "__main__":
    main()
