"""Prototype inspired by Pinterest's \"Unlocking Efficient Ad Retrieval: Offline Approximate Nearest Neighbors in Pinterest Ads\" (Jun 12, 2025).

This script contrasts:
- Online ANN: request-time ANN search (baseline in the post)
- Offline ANN: batch ANN search stored as <key, neighbors> + online KV lookup (main technique in the post)

Assumptions (not stated in the post):
- Python + NumPy with exact cosine top-K (no HNSW/IVF library dependency)
- Synthetic data sizes / head-vs-tail traffic mix for benchmarking on a laptop
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Dict, List

import numpy as np


def normalize_rows(x: np.ndarray) -> np.ndarray:
    """Normalize each row vector to unit length for cosine similarity."""
    n = np.linalg.norm(x, axis=1, keepdims=True) + 1e-12
    return x / n


def topk_cosine(query_vec: np.ndarray, item_mat: np.ndarray, k: int) -> np.ndarray:
    """
    Exact top-K by cosine similarity.
    Post context: Pinterest compared ANN algorithms (HNSW -> IVF); we use exact scan for simplicity.
    """
    sims = item_mat @ query_vec  # (N,)
    if k >= sims.shape[0]:
        return np.argsort(-sims)
    idx = np.argpartition(-sims, k)[:k]
    idx = idx[np.argsort(-sims[idx])]
    return idx


@dataclass
class World:
    item_embeddings: np.ndarray          # (N_items, D) normalized
    query_embeddings: np.ndarray         # (N_queries, D) normalized
    ad_index: Dict[int, List[int]]       # neighbor_id -> [ad_ids]


class OnlineANNService:
    """Online ANN path: compute neighbors per request (post: ANN search executed in real-time)."""

    def __init__(self, world: World):
        self.world = world
        self.ann_search_calls = 0

    def retrieve_ads(self, query_vec: np.ndarray, k: int) -> List[int]:
        self.ann_search_calls += 1
        nbr_ids = topk_cosine(query_vec, self.world.item_embeddings, k)
        ads: List[int] = []
        for nid in nbr_ids:
            ads.extend(self.world.ad_index.get(int(nid), []))
        return ads


class OfflineANNIndexer:
    """
    Offline ANN workflow: prepare list of query embeddings; run ANN search offline; store <key, neighbors>.
    """

    def __init__(self, world: World):
        self.world = world

    def build_kv(self, query_keys: List[int], k: int) -> Dict[int, List[int]]:
        kv: Dict[int, List[int]] = {}
        for qk in query_keys:
            qv = self.world.query_embeddings[qk]
            nbr_ids = topk_cosine(qv, self.world.item_embeddings, k)
            kv[qk] = [int(x) for x in nbr_ids]
        return kv


class OfflineLookupService:
    """Online phase for offline ANN: lookup neighbors by key, then exact match retrieval."""

    def __init__(self, world: World, kv: Dict[int, List[int]]):
        self.world = world
        self.kv = kv
        self.kv_hits = 0
        self.kv_misses = 0

    def retrieve_ads(self, query_key: int, k: int) -> List[int]:
        nbrs = self.kv.get(query_key)
        if nbrs is None:
            self.kv_misses += 1
            # Post limitation: offline cannot serve real-time queries lacking precomputed keys; no fallback here.
            return []
        self.kv_hits += 1
        nbr_ids = nbrs[:k]  # Store surplus offline; slice online (mitigation mentioned in the post).
        ads: List[int] = []
        for nid in nbr_ids:
            ads.extend(self.world.ad_index.get(int(nid), []))
        return ads


def build_synthetic_world(
    n_items: int = 80_000,
    n_queries: int = 30_000,
    dim: int = 96,
    ads_per_item: int = 2,
    seed: int = 7,
) -> World:
    """Create synthetic embeddings + an ID-based ad index for exact-match retrieval."""
    rng = np.random.default_rng(seed)
    item_emb = normalize_rows(rng.normal(size=(n_items, dim)).astype(np.float32))
    query_emb = normalize_rows(rng.normal(size=(n_queries, dim)).astype(np.float32))

    ad_index: Dict[int, List[int]] = {}
    ad_id = 0
    for item_id in range(n_items):
        ad_index[item_id] = list(range(ad_id, ad_id + ads_per_item))
        ad_id += ads_per_item

    return World(item_embeddings=item_emb, query_embeddings=query_emb, ad_index=ad_index)


def percentile(xs: List[float], p: float) -> float:
    xs2 = sorted(xs)
    if not xs2:
        return float("nan")
    idx = int(round((len(xs2) - 1) * p))
    return xs2[idx]


def benchmark(
    world: World,
    k: int,
    n_requests: int = 5_000,
    head_frac: float = 0.6,
    offline_surplus_factor: int = 2,
) -> None:
    """
    Benchmarks online ANN vs offline lookup.

    head_frac: fraction of requests that hit precomputed "head" queries (Assumption).
    offline_surplus_factor: store surplus neighbors offline to mitigate fixed-K limitation (post mitigation).
    """
    rng = np.random.default_rng(42)

    online = OnlineANNService(world)

    n_head = int(world.query_embeddings.shape[0] * head_frac)
    head_keys = list(range(n_head))
    indexer = OfflineANNIndexer(world)
    kv = indexer.build_kv(head_keys, k * offline_surplus_factor)
    offline = OfflineLookupService(world, kv)

    head_count = int(n_requests * head_frac)
    tail_count = n_requests - head_count
    req_keys = (
        rng.integers(low=0, high=n_head, size=head_count).tolist()
        + rng.integers(low=n_head, high=world.query_embeddings.shape[0], size=tail_count).tolist()
    )
    rng.shuffle(req_keys)

    t_online: List[float] = []
    c_online: List[int] = []
    for qk in req_keys:
        qv = world.query_embeddings[qk]
        t0 = time.perf_counter()
        ads = online.retrieve_ads(qv, k)
        t1 = time.perf_counter()
        t_online.append((t1 - t0) * 1000.0)
        c_online.append(len(ads))

    t_offline: List[float] = []
    c_offline: List[int] = []
    for qk in req_keys:
        t0 = time.perf_counter()
        ads = offline.retrieve_ads(int(qk), k)
        t1 = time.perf_counter()
        t_offline.append((t1 - t0) * 1000.0)
        c_offline.append(len(ads))

    print("\n=== Offline ANN vs Online ANN (prototype; sizes/traffic are assumptions) ===")
    print(f"K={k}, requests={n_requests}, head_frac={head_frac}, offline_surplus_factor={offline_surplus_factor}")
    print("")
    print(f"{'Metric':<28} | {'Online ANN':>14} | {'Offline lookup':>14}")
    print("-" * 64)
    print(f"{'Latency p50 (ms)':<28} | {percentile(t_online, 0.50):>14.3f} | {percentile(t_offline, 0.50):>14.3f}")
    print(f"{'Latency p95 (ms)':<28} | {percentile(t_online, 0.95):>14.3f} | {percentile(t_offline, 0.95):>14.3f}")
    print(f"{'Avg candidate count':<28} | {np.mean(c_online):>14.2f} | {np.mean(c_offline):>14.2f}")
    print("")
    print("Cost proxy (post: eliminate repetitive ANN searches per query embedding):")
    print(f"  Online ANN searches executed: {online.ann_search_calls}")
    print(f"  Offline KV hits/misses: {offline.kv_hits}/{offline.kv_misses}")
    print("")
    print("Notes mapped to post:")
    print("- Offline lookup is fast because it replaces request-time ANN search with storage lookup.")
    print("- Offline misses illustrate the post's real-time limitation when query context is not precomputed.")
    print("- Candidate count can be made similar by tuning K or storing surplus neighbors (directional).")


def main() -> None:
    world = build_synthetic_world()
    benchmark(
        world,
        k=50,
        n_requests=5_000,
        head_frac=0.6,
        offline_surplus_factor=2,
    )


if __name__ == "__main__":
    main()
