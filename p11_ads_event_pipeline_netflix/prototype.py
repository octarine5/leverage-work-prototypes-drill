#!/usr/bin/env python3
"""
Playground version of the Netflix Ads Event Processing pipeline evolution.

Shows how shrinking tokens via a registry and centralizing decrypt/enrich/hash
work improves throughput and reduces redundant compute across consumers.
Kafka/Flink/registry concepts are simulated in-memory for clarity.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Tuple
import argparse
import base64
import hashlib
import json
import math
import random
import statistics
import string
import time


# -----------------------------
# Helpers (toy crypto + IDs)
# -----------------------------
def toy_encrypt(b: bytes, key: int = 173) -> bytes:
    return bytes([x ^ key for x in b])


def make_token(payload: dict) -> bytes:
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    enc = toy_encrypt(raw)
    return base64.urlsafe_b64encode(enc)


def parse_token(token: bytes) -> dict:
    enc = base64.urlsafe_b64decode(token)
    raw = toy_encrypt(enc)
    return json.loads(raw.decode("utf-8"))


def rand_id(prefix: str, n: int = 12) -> str:
    return prefix + "_" + "".join(random.choices(string.ascii_lowercase + string.digits, k=n))


def percentile(values: List[int], pct: float) -> float:
    if not values:
        return 0.0
    sorted_vals = sorted(values)
    k = (len(sorted_vals) - 1) * pct
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return float(sorted_vals[int(k)])
    return float(sorted_vals[f] + (sorted_vals[c] - sorted_vals[f]) * (k - f))


# -----------------------------
# Data models
# -----------------------------
@dataclass
class UnifiedEvent:
    ad_id: str
    event_name: str
    ad_id_hash: str
    tracking_urls: List[str]
    price_micros: int


# -----------------------------
# Workload generator
# -----------------------------
def build_workload(num_ads: int, events_per_ad: int, avg_trackers: int, seed: int | None) -> Tuple[List[bytes], List[bytes], Dict[str, dict]]:
    """
    Baseline token: contains tracking_urls + pricing (bloated token).
    Improved token: contains ad_id + metadata_id + event_name (references only).
    """
    if seed is not None:
        random.seed(seed)

    registry: Dict[str, dict] = {}
    baseline_tokens: List[bytes] = []
    improved_tokens: List[bytes] = []

    event_types = ["IMPRESSION", "START", "FIRST_QUARTILE", "MIDPOINT", "THIRD_QUARTILE", "COMPLETE"]

    for _ in range(num_ads):
        ad_id = rand_id("ad")
        metadata_id = rand_id("meta")

        # Tracker count per ad; higher variance makes the token bloat visible.
        tracker_count = max(1, int(random.gauss(avg_trackers, max(1, avg_trackers * 0.2))))
        trackers = [f"https://t.example.com/{rand_id('trk', 8)}?a={ad_id}" for _ in range(tracker_count)]
        price = random.randint(10_000, 500_000)  # micros

        registry[metadata_id] = {"ad_id": ad_id, "tracking_urls": trackers, "price_micros": price}

        for _e in range(events_per_ad):
            event_name = random.choice(event_types)

            baseline_payload = {
                "ad_id": ad_id,
                "event_name": event_name,
                "tracking_urls": trackers,
                "price_micros": price,
            }
            baseline_tokens.append(make_token(baseline_payload))

            improved_payload = {
                "ad_id": ad_id,
                "metadata_id": metadata_id,
                "event_name": event_name,
            }
            improved_tokens.append(make_token(improved_payload))

    random.shuffle(baseline_tokens)
    random.shuffle(improved_tokens)
    return baseline_tokens, improved_tokens, registry


# -----------------------------
# Consumers (simulate responsibilities)
# -----------------------------
def consumer_frequency_cap(evt: UnifiedEvent, counter: Dict[str, int]) -> None:
    # Tracks impressions by hashed identity (mirrors frequency capping).
    if evt.event_name == "IMPRESSION":
        counter[evt.ad_id_hash] = counter.get(evt.ad_id_hash, 0) + 1


def consumer_metrics(evt: UnifiedEvent, metrics: Dict[str, int]) -> None:
    # Simple metrics counter (mirrors streaming metrics).
    metrics[evt.event_name] = metrics.get(evt.event_name, 0) + 1


def consumer_vendor_handler(evt: UnifiedEvent, sink: List[int]) -> None:
    # Simulate iterating over many tracking URLs (vendor callbacks).
    accumulator = 0
    for url in evt.tracking_urls:
        accumulator ^= hash(url)
    sink.append(accumulator & 0xFFFF)


# -----------------------------
# Baseline vs Improved runners
# -----------------------------
def run_baseline(tokens: List[bytes]) -> dict:
    freq: Dict[str, int] = {}
    metrics: Dict[str, int] = {}
    sink: List[int] = []
    token_sizes: List[int] = []
    parse_ops = hash_ops = 0

    t0 = time.perf_counter()
    for tok in tokens:
        token_sizes.append(len(tok))

        # Anti-pattern: each consumer decrypts/parses and hashes independently.
        for _ in range(3):
            payload = parse_token(tok)
            parse_ops += 1
            ad_id_hash = hashlib.sha256(payload["ad_id"].encode()).hexdigest()
            hash_ops += 1

            evt = UnifiedEvent(
                ad_id=payload["ad_id"],
                event_name=payload["event_name"],
                ad_id_hash=ad_id_hash,
                tracking_urls=payload["tracking_urls"],
                price_micros=payload.get("price_micros", 0),
            )
            consumer_frequency_cap(evt, freq)
            consumer_metrics(evt, metrics)
            consumer_vendor_handler(evt, sink)

    dt = time.perf_counter() - t0
    p95 = percentile(token_sizes, 0.95)
    return {
        "seconds": dt,
        "events": len(tokens),
        "avg_token_bytes": statistics.mean(token_sizes) if token_sizes else 0.0,
        "p95_token_bytes": p95,
        "parse_ops": parse_ops,
        "hash_ops": hash_ops,
    }


def run_improved(tokens: List[bytes], registry: Dict[str, dict]) -> dict:
    freq: Dict[str, int] = {}
    metrics: Dict[str, int] = {}
    sink: List[int] = []
    token_sizes: List[int] = []
    parse_ops = hash_ops = registry_lookups = 0

    t0 = time.perf_counter()
    for tok in tokens:
        token_sizes.append(len(tok))

        # Centralized Ads Event Publisher: decrypt/enrich/hash once.
        payload = parse_token(tok)
        parse_ops += 1
        meta = registry[payload["metadata_id"]]
        registry_lookups += 1

        ad_id = payload["ad_id"]
        ad_id_hash = hashlib.sha256(ad_id.encode()).hexdigest()
        hash_ops += 1

        evt = UnifiedEvent(
            ad_id=ad_id,
            event_name=payload["event_name"],
            ad_id_hash=ad_id_hash,
            tracking_urls=meta["tracking_urls"],
            price_micros=meta["price_micros"],
        )
        consumer_frequency_cap(evt, freq)
        consumer_metrics(evt, metrics)
        consumer_vendor_handler(evt, sink)

    dt = time.perf_counter() - t0
    p95 = percentile(token_sizes, 0.95)
    return {
        "seconds": dt,
        "events": len(tokens),
        "avg_token_bytes": statistics.mean(token_sizes) if token_sizes else 0.0,
        "p95_token_bytes": p95,
        "parse_ops": parse_ops,
        "hash_ops": hash_ops,
        "registry_lookups": registry_lookups,
    }


# -----------------------------
# Reporting helpers
# -----------------------------
def _row(name: str, r: dict) -> List[str]:
    throughput = r["events"] / r["seconds"] if r["seconds"] else 0.0
    return [
        name,
        f'{r["seconds"]:.3f}',
        f"{throughput:,.0f}",
        f'{r["avg_token_bytes"]:.1f}',
        f'{r["p95_token_bytes"]:.0f}',
        str(r["parse_ops"]),
    ]


def print_table(name_a: str, a: dict, name_b: str, b: dict) -> None:
    rows = [
        ["Variant", "Time(s)", "Throughput(ev/s)", "AvgToken(B)", "P95Token(B)", "ParseOps"],
        _row(name_a, a),
        _row(name_b, b),
    ]
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    for row in rows:
        print(" | ".join(row[i].ljust(widths[i]) for i in range(len(row))))
    print()


def summarize_deltas(base: dict, imp: dict) -> None:
    speedup = (base["seconds"] / imp["seconds"]) if imp["seconds"] else float("inf")
    token_shrink = 1.0 - (imp["avg_token_bytes"] / base["avg_token_bytes"]) if base["avg_token_bytes"] else 0.0
    parse_reduction = 1.0 - (imp["parse_ops"] / base["parse_ops"]) if base["parse_ops"] else 0.0
    print(f"Speedup: {speedup:.1f}x")
    print(f"Avg token shrink: {token_shrink*100:.1f}%")
    print(f"Parse operations reduced: {parse_reduction*100:.1f}%")
    print("Lift sources: smaller reference tokens + single decrypt/enrich/hash in the publisher.\n")


# -----------------------------
# Entrypoint
# -----------------------------
def main() -> None:
    parser = argparse.ArgumentParser(description="Baseline vs improved ads event pipeline playground.")
    parser.add_argument("--ads", type=int, default=2000, help="Number of unique ads in the workload.")
    parser.add_argument("--events-per-ad", type=int, default=20, help="Events emitted per ad.")
    parser.add_argument("--avg-trackers", type=int, default=12, help="Average trackers per ad (device/token pressure).")
    parser.add_argument("--seed", type=int, default=None, help="Optional random seed for reproducibility.")
    args = parser.parse_args()

    baseline_tokens, improved_tokens, registry = build_workload(
        num_ads=args.ads,
        events_per_ad=args.events_per_ad,
        avg_trackers=args.avg_trackers,
        seed=args.seed,
    )

    base = run_baseline(baseline_tokens)
    imp = run_improved(improved_tokens, registry)

    print_table("Baseline", base, "Improved", imp)
    summarize_deltas(base, imp)


if __name__ == "__main__":
    main()

