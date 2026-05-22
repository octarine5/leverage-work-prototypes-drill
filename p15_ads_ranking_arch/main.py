"""
Prototype: Multi-stage ranking as cascading approximations of an impossible "perfect scorer".

Grounded-in-post principles this code demonstrates:
- You can't score every item (need approximations under latency/cost budgets). (post concept)
- "Funnel" is a simplification; reality is a DAG with parallel candidate sources. (post says candidate sources run in parallel)
- Avoid the "Hero Retriever" anti-pattern: use an ensemble (semantic + CF + popularity). (post examples)
- Filtering is continuous and should happen before retrieval to shrink search space. (post examples: in-stock/open now)

Assumptions (not in post):
- Specific math for semantic similarity (cosine), CF heuristic, and ordering/diversity logic.
- Synthetic data generation, request distribution, and benchmark sizes.
"""

from __future__ import annotations

import math
import random
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Dict, List, Tuple

try:
    import numpy as np
except ImportError as exc:
    raise RuntimeError("This prototype requires numpy. Install with: pip install numpy") from exc


@dataclass(frozen=True)
class Item:
    item_id: int
    embedding: np.ndarray          # Assumption: embedding exists for semantic retrieval
    popularity: float              # Assumption: used for "most popular / trending" heuristic
    category: int                  # Assumption: used for simple ordering constraints
    in_stock: bool                 # Post example: in-stock filter
    open_now: bool                 # Post example: open now filter


@dataclass(frozen=True)
class Context:
    require_in_stock: bool
    require_open_now: bool


@dataclass
class Catalog:
    items: List[Item]
    item_matrix: np.ndarray        # shape [N, D]
    popularity: np.ndarray         # shape [N]
    in_stock: np.ndarray           # shape [N]
    open_now: np.ndarray           # shape [N]
    category: np.ndarray           # shape [N]
    # Assumption: user history used for collaborative filtering-ish retrieval
    user_history: Dict[int, List[int]]  # user_id -> list[item_id]


def build_synthetic_catalog(
    n_items: int = 200_000, d: int = 64, n_users: int = 50_000, seed: int = 7
) -> Catalog:
    # Assumption: synthetic dataset
    rng = np.random.default_rng(seed)
    item_matrix = rng.normal(size=(n_items, d)).astype(np.float32)
    item_matrix /= (np.linalg.norm(item_matrix, axis=1, keepdims=True) + 1e-9)

    popularity = rng.random(n_items).astype(np.float32)
    in_stock = rng.random(n_items) > 0.2
    open_now = rng.random(n_items) > 0.3
    category = rng.integers(low=0, high=50, size=n_items, dtype=np.int32)

    items = [
        Item(i, item_matrix[i], float(popularity[i]), int(category[i]), bool(in_stock[i]), bool(open_now[i]))
        for i in range(n_items)
    ]

    # Assumption: user histories
    user_history: Dict[int, List[int]] = {}
    for u in range(n_users):
        k = int(rng.integers(20, 61))  # each user has 20-60 historical interactions
        user_history[u] = rng.integers(0, n_items, size=k).tolist()

    return Catalog(
        items=items,
        item_matrix=item_matrix,
        popularity=popularity,
        in_stock=in_stock.astype(bool),
        open_now=open_now.astype(bool),
        category=category,
        user_history=user_history,
    )


def eligible_mask(catalog: Catalog, ctx: Context) -> np.ndarray:
    mask = np.ones(len(catalog.items), dtype=bool)
    if ctx.require_in_stock:
        mask &= catalog.in_stock
    if ctx.require_open_now:
        mask &= catalog.open_now
    return mask


# -------- Candidate sources (retrievers) --------

def semantic_retriever(query_vec: np.ndarray, catalog: Catalog, mask: np.ndarray, k: int) -> np.ndarray:
    # Assumption: semantic retrieval implemented as cosine/dot product against normalized embeddings
    sims = catalog.item_matrix @ query_vec
    sims = np.where(mask, sims, -1e9)
    if k >= len(sims):
        return np.argsort(-sims)
    idx = np.argpartition(-sims, k)[:k]
    return idx[np.argsort(-sims[idx])]


def popularity_retriever(catalog: Catalog, mask: np.ndarray, k: int) -> np.ndarray:
    # Assumption: "new & trending / most popular" heuristic retrieval
    scores = np.where(mask, catalog.popularity, -1e9)
    idx = np.argpartition(-scores, k)[:k]
    return idx[np.argsort(-scores[idx])]


def cf_retriever(user_id: int, catalog: Catalog, mask: np.ndarray, k: int) -> np.ndarray:
    # Assumption: lightweight collaborative-filtering-ish retrieval:
    # take user's history and retrieve items sharing category with history, plus some popularity bias.
    hist = catalog.user_history.get(user_id, [])
    if not hist:
        return popularity_retriever(catalog, mask, k)

    hist_cats = catalog.category[np.array(hist, dtype=np.int32)]
    cat_counts = {}
    for c in hist_cats:
        cat_counts[int(c)] = cat_counts.get(int(c), 0) + 1

    cat_score = np.zeros(len(catalog.items), dtype=np.float32)
    for c, cnt in cat_counts.items():
        cat_score[catalog.category == c] = float(cnt)

    scores = 0.7 * cat_score + 0.3 * catalog.popularity
    scores = np.where(mask, scores, -1e9)
    idx = np.argpartition(-scores, k)[:k]
    return idx[np.argsort(-scores[idx])]


# -------- Scoring + Ordering --------

def score_candidates(query_vec: np.ndarray, candidates: np.ndarray, catalog: Catalog) -> np.ndarray:
    # Assumption: "scoring stage" is more expensive than retrieval scoring.
    # We simulate extra compute by combining semantic similarity + popularity with a tiny nonlinear transform.
    embs = catalog.item_matrix[candidates]
    sims = embs @ query_vec
    pop = catalog.popularity[candidates]
    scores = sims + 0.15 * np.log1p(10.0 * pop)  # nonlinear mix (assumption)
    return scores.astype(np.float32)


def order_with_diversity(candidates: np.ndarray, scores: np.ndarray, catalog: Catalog, max_per_cat: int = 3) -> np.ndarray:
    # Assumption: ordering stage applies "listwise logic like diversity" (post mentions diversity later; details assumed)
    order = candidates[np.argsort(-scores)]
    out = []
    per_cat = {}
    for item_id in order:
        c = int(catalog.category[item_id])
        if per_cat.get(c, 0) >= max_per_cat:
            continue
        per_cat[c] = per_cat.get(c, 0) + 1
        out.append(item_id)
    return np.array(out, dtype=np.int32)


# -------- Baseline vs Improved pipelines --------

def baseline_rank(
    user_id: int,
    query_vec: np.ndarray,
    ctx: Context,
    catalog: Catalog,
    k_retrieve: int = 1000,
    k_final: int = 50,
) -> Tuple[np.ndarray, Dict[str, int]]:
    """
    Baseline intentionally demonstrates the post's traps:
    - "Hero Retriever": semantic only
    - Filtering as an afterthought: apply eligibility after retrieval/scoring
    """
    mask_all = np.ones(len(catalog.items), dtype=bool)

    cand = semantic_retriever(query_vec, catalog, mask_all, k_retrieve)

    # Post says filters should be applied before retrieval; baseline violates that.
    post_mask = eligible_mask(catalog, ctx)
    cand = cand[post_mask[cand]]

    scores = score_candidates(query_vec, cand, catalog)
    ordered = cand[np.argsort(-scores)]
    return ordered[:k_final], {"candidates_scored": int(len(cand)), "retrieval_sources": 1}


def improved_rank(
    user_id: int,
    query_vec: np.ndarray,
    ctx: Context,
    catalog: Catalog,
    k_each: int = 700,
    k_merge: int = 1200,
    k_final: int = 50,
) -> Tuple[np.ndarray, Dict[str, int]]:
    """
    Improved version grounded in post principles:
    - Pre-filter constraints before retrieval to shrink search space
    - Ensemble retrieval (semantic + CF + popularity)
    - Parallel candidate sources (DAG-ish)
    - Continuous filtering (pre + post)
    """
    pre_mask = eligible_mask(catalog, ctx)

    # candidate sources "run in parallel" (post)
    with ThreadPoolExecutor(max_workers=3) as ex:
        fut_sem = ex.submit(semantic_retriever, query_vec, catalog, pre_mask, k_each)
        fut_cf = ex.submit(cf_retriever, user_id, catalog, pre_mask, k_each)
        fut_pop = ex.submit(popularity_retriever, catalog, pre_mask, k_each)

        sem = fut_sem.result()
        cf = fut_cf.result()
        pop = fut_pop.result()

    merged = np.unique(np.concatenate([sem, cf, pop]))

    # keep top k_merge by a cheap pre-score (semantic sim) to bound scoring cost (assumption)
    cheap = catalog.item_matrix[merged] @ query_vec
    if len(merged) > k_merge:
        idx = np.argpartition(-cheap, k_merge)[:k_merge]
        merged = merged[idx]

    # Post-filter again (continuous filtering) (post says filtering happens at multiple points)
    post_mask = eligible_mask(catalog, ctx)
    merged = merged[post_mask[merged]]

    scores = score_candidates(query_vec, merged, catalog)
    ordered = order_with_diversity(merged, scores, catalog)
    return ordered[:k_final], {"candidates_scored": int(len(merged)), "retrieval_sources": 3}


# -------- Benchmark harness --------

def percentile(xs: List[float], p: float) -> float:
    xs_sorted = sorted(xs)
    if not xs_sorted:
        return float("nan")
    idx = int(math.ceil(p / 100.0 * len(xs_sorted))) - 1
    idx = max(0, min(idx, len(xs_sorted) - 1))
    return xs_sorted[idx]


def benchmark(rank_fn, catalog: Catalog, n_requests: int = 2000, seed: int = 123) -> Dict[str, float]:
    rng = np.random.default_rng(seed)
    lat_ms = []
    scored = 0
    for _ in range(n_requests):
        user_id = int(rng.integers(0, len(catalog.user_history)))

        query_vec = rng.normal(size=(catalog.item_matrix.shape[1],)).astype(np.float32)
        query_vec /= (np.linalg.norm(query_vec) + 1e-9)

        # Assumption: half the time we require both constraints to stress pre-filter
        ctx = Context(
            require_in_stock=bool(rng.random() < 0.5),
            require_open_now=bool(rng.random() < 0.5),
        )

        t0 = time.perf_counter()
        _, stats = rank_fn(user_id, query_vec, ctx, catalog)
        t1 = time.perf_counter()
        lat_ms.append((t1 - t0) * 1000.0)
        scored += stats["candidates_scored"]

    return {
        "p50_ms": percentile(lat_ms, 50),
        "p95_ms": percentile(lat_ms, 95),
        "p99_ms": percentile(lat_ms, 99),
        "avg_ms": sum(lat_ms) / len(lat_ms),
        "avg_candidates_scored": scored / n_requests,
        "n_requests": n_requests,
    }


def format_table(baseline: Dict[str, float], improved: Dict[str, float]) -> str:
    headers = ["metric", "baseline", "improved", "delta"]
    rows = []
    for key in ["p50_ms", "p95_ms", "p99_ms", "avg_ms", "avg_candidates_scored"]:
        delta = improved[key] - baseline[key]
        rows.append([key, f"{baseline[key]:.3f}", f"{improved[key]:.3f}", f"{delta:+.3f}"])

    colw = [max(len(r[c]) for r in ([headers] + rows)) for c in range(4)]

    def fmt(row: List[str]) -> str:
        return " | ".join(row[c].ljust(colw[c]) for c in range(4))

    lines = [fmt(headers), "-+-".join("-" * w for w in colw)]
    lines.extend(fmt(r) for r in rows)
    return "\n".join(lines)


def main():
    catalog = build_synthetic_catalog()

    b = benchmark(baseline_rank, catalog)
    i = benchmark(improved_rank, catalog)

    print("\n=== Benchmark (synthetic; assumptions apply) ===")
    print(format_table(b, i))


if __name__ == "__main__":
    main()
