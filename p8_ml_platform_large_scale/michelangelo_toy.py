"""
Toy prototype inspired by Uber Michelangelo.

It demonstrates:
- Training/serving consistency via a shared feature DSL in model config.
- Feature Store fetch path (simulated Cassandra) vs per-request computation baseline.
- Model repository + serving container with UUID/tag routing.
- Simple benchmark showing latency/throughput trade-offs.
"""

from __future__ import annotations

import argparse
import random
import statistics
import time
import uuid
from collections import defaultdict, deque
from typing import Callable, Deque, Dict, Iterable, List, Optional, Tuple


# -----------------------------
# Feature Store (simulated Cassandra)
# -----------------------------
class FeatureStore:
    def __init__(self) -> None:
        self.kv: Dict[Tuple[str, int], Optional[float]] = {}

    def put(self, feature_name: str, entity_id: int, value: Optional[float]) -> None:
        self.kv[(feature_name, entity_id)] = value

    def get(self, feature_name: str, entity_id: int, default: Optional[float] = None) -> Optional[float]:
        return self.kv.get((feature_name, entity_id), default)


# -----------------------------
# Feature DSL (very small)
# In Michelangelo the DSL is a subset of Scala and is used at train + serve time.
# Here we represent it as a list of transforms compiled to callables.
# -----------------------------
DSLTransform = Callable[[Dict[str, float]], Dict[str, float]]


def compile_feature_dsl(exprs: List[str]) -> List[DSLTransform]:
    compiled: List[DSLTransform] = []
    for expr in exprs:
        if expr == "hour_of_day(ts)":
            compiled.append(lambda ctx: {**ctx, "hour": ctx["ts"] % 24})
        elif expr == "fillna(x,0)":
            compiled.append(lambda ctx: {**ctx, **{k: (0 if v is None else v) for k, v in ctx.items()}})
        else:
            raise ValueError(f"Unknown DSL expr: {expr}")
    return compiled


def apply_dsl(compiled: List[DSLTransform], ctx: Dict[str, float]) -> Dict[str, float]:
    for fn in compiled:
        ctx = fn(ctx)
    return ctx


# -----------------------------
# Model + repository
# -----------------------------
class ToyLinearModel:
    def __init__(self, w: float, b: float) -> None:
        self.w = w
        self.b = b

    def score(self, x: float) -> float:
        return self.w * x + self.b


class ModelRepo:
    def __init__(self) -> None:
        self.models: Dict[str, Dict] = {}

    def save(self, record: Dict) -> None:
        self.models[record["uuid"]] = record

    def load(self, model_uuid: str) -> Dict:
        return self.models[model_uuid]


# -----------------------------
# Serving container
# -----------------------------
class ServingContainer:
    def __init__(self, feature_store: FeatureStore) -> None:
        self.feature_store = feature_store
        self.by_uuid: Dict[str, Tuple[ToyLinearModel, List[DSLTransform]]] = {}
        self.by_tag: Dict[str, str] = {}

    def deploy(self, model_uuid: str, model: ToyLinearModel, compiled_dsl: List[DSLTransform], tag: Optional[str] = None) -> None:
        self.by_uuid[model_uuid] = (model, compiled_dsl)
        if tag:
            self.by_tag[tag] = model_uuid

    def predict(self, request: Dict, model_uuid: Optional[str] = None, tag: Optional[str] = None, fetch_from_store: bool = True) -> float:
        if tag is not None:
            model_uuid = self.by_tag[tag]
        if model_uuid is None or model_uuid not in self.by_uuid:
            raise ValueError("model_uuid or tag must reference a deployed model")

        model, compiled_dsl = self.by_uuid[model_uuid]
        ctx: Dict[str, float] = {"ts": request["ts"], "restaurant_id": request["restaurant_id"]}  # raw inputs

        if fetch_from_store:
            ctx["avg_prep_1h"] = self.feature_store.get("avg_prep_1h", ctx["restaurant_id"], None)
        else:
            ctx["avg_prep_1h"] = request.get("avg_prep_1h_direct")  # per-request computed baseline path

        ctx = apply_dsl(compiled_dsl, ctx)
        feature_value = ctx["avg_prep_1h"] if ctx["avg_prep_1h"] is not None else 0.0
        return model.score(feature_value)


# -----------------------------
# Baseline per-request feature computation
# -----------------------------
def baseline_compute_avg_prep_1h(events_deque: Deque[Tuple[int, int, float]], restaurant_id: int, now_ts: int) -> Optional[float]:
    total = 0.0
    count = 0
    for (ts, rid, prep) in events_deque:
        if rid == restaurant_id and (now_ts - ts) <= 1:
            total += prep
            count += 1
    return (total / count) if count else None


# -----------------------------
# Pipelines: batch precompute (7d) and streaming (1h)
# -----------------------------
def batch_precompute_7d(events: Iterable[Tuple[int, int, float]], store: FeatureStore, max_ts: int) -> None:
    per: Dict[int, List[float]] = defaultdict(lambda: [0.0, 0])
    for (ts, rid, prep) in events:
        if (max_ts - ts) <= 7:
            per[rid][0] += prep
            per[rid][1] += 1
    for rid, (total, count) in per.items():
        store.put("avg_prep_7d", rid, (total / count) if count else None)


def streaming_update_1h(events_deque: Deque[Tuple[int, int, float]], store: FeatureStore, now_ts: int) -> None:
    per: Dict[int, List[float]] = defaultdict(lambda: [0.0, 0])
    for (ts, rid, prep) in events_deque:
        if (now_ts - ts) <= 1:
            per[rid][0] += prep
            per[rid][1] += 1
    for rid, (total, count) in per.items():
        store.put("avg_prep_1h", rid, (total / count) if count else None)


# -----------------------------
# Benchmark
# -----------------------------
def pct(xs: List[float], p: int) -> Optional[float]:
    if not xs:
        return None
    xs_sorted = sorted(xs)
    k = int((p / 100.0) * (len(xs_sorted) - 1))
    return xs_sorted[k]


def bench(container: ServingContainer, events_deque: Deque[Tuple[int, int, float]], mode: str, n: int = 20000, hot_skew: bool = False) -> Dict[str, float]:
    lat_us: List[float] = []
    ok = 0
    for i in range(n):
        rid = 1 if (hot_skew and random.random() < 0.8) else random.randint(1, 500)
        now_ts = 1000 + (i % 24) / 24.0
        req = {"restaurant_id": rid, "ts": int(now_ts)}
        t0 = time.perf_counter_ns()

        if mode == "baseline_direct_scan":
            req["avg_prep_1h_direct"] = baseline_compute_avg_prep_1h(events_deque, rid, req["ts"])
            _ = container.predict(req, tag="prod", fetch_from_store=False)
        elif mode == "improved_store_fetch":
            _ = container.predict(req, tag="prod", fetch_from_store=True)
        else:
            raise ValueError(f"Unknown mode: {mode}")

        t1 = time.perf_counter_ns()
        lat_us.append((t1 - t0) / 1000.0)
        ok += 1

    total_seconds = sum(lat_us) / 1e6
    return {
        "n": ok,
        "p50_us": pct(lat_us, 50),
        "p95_us": pct(lat_us, 95),
        "p99_us": pct(lat_us, 99),
        "avg_us": statistics.mean(lat_us),
        "throughput_rps": ok / total_seconds if total_seconds else 0.0,
    }


# -----------------------------
# Synthetic data builder
# -----------------------------
def build_events(num_events: int, num_restaurants: int) -> Deque[Tuple[int, int, float]]:
    events_deque: Deque[Tuple[int, int, float]] = deque(maxlen=num_events)
    for i in range(num_events):
        ts = 1000 + (i % 24) / 24.0
        rid = random.randint(1, num_restaurants)
        prep = max(1.0, random.gauss(15, 5))
        events_deque.append((int(ts), rid, prep))
    return events_deque


def build_model_and_container(feature_store: FeatureStore) -> Tuple[str, ToyLinearModel, ServingContainer]:
    compiled = compile_feature_dsl(["fillna(x,0)", "hour_of_day(ts)"])
    model_uuid = str(uuid.uuid4())
    model = ToyLinearModel(w=1.0, b=0.0)
    container = ServingContainer(feature_store)
    container.deploy(model_uuid, model, compiled, tag="prod")
    return model_uuid, model, container


# -----------------------------
# CLI
# -----------------------------
def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Toy Michelangelo-like benchmark.")
    parser.add_argument("--seed", type=int, default=0, help="Random seed.")
    parser.add_argument("--events", type=int, default=200000, help="Number of synthetic events.")
    parser.add_argument("--restaurants", type=int, default=500, help="Number of restaurant entities.")
    parser.add_argument("--iters", type=int, default=20000, help="Number of prediction iterations per variant.")
    parser.add_argument("--hot-skew", action="store_true", help="Enable hot key skew on restaurant_id=1.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    random.seed(args.seed)

    events_deque = build_events(args.events, args.restaurants)
    max_ts = max(ts for (ts, _, _) in events_deque)

    store = FeatureStore()
    batch_precompute_7d(events_deque, store, max_ts=max_ts)
    streaming_update_1h(events_deque, store, now_ts=max_ts)

    _, _, container = build_model_and_container(store)

    base = bench(container, events_deque, "baseline_direct_scan", n=args.iters, hot_skew=args.hot_skew)
    improved = bench(container, events_deque, "improved_store_fetch", n=args.iters, hot_skew=args.hot_skew)

    header = "Variant,n,p50_us,p95_us,p99_us,avg_us,throughput_rps"
    print(header)
    print(
        "BaselineDirectScan,"
        f"{base['n']},"
        f"{base['p50_us']:.2f},"
        f"{base['p95_us']:.2f},"
        f"{base['p99_us']:.2f},"
        f"{base['avg_us']:.2f},"
        f"{base['throughput_rps']:.2f}"
    )
    print(
        "ImprovedStoreFetch,"
        f"{improved['n']},"
        f"{improved['p50_us']:.2f},"
        f"{improved['p95_us']:.2f},"
        f"{improved['p99_us']:.2f},"
        f"{improved['avg_us']:.2f},"
        f"{improved['throughput_rps']:.2f}"
    )


if __name__ == "__main__":
    main()
