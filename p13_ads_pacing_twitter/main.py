"""
Playground simulation of Twitter's ads pacing service redesign.
Maps concepts from the blog post into a runnable, educational prototype:
- Baseline: request-based pacing inside a monolith.
- Improved: time-based pacing service with sharding, single-writer publishing, and safeguards.
- Storage optimization for experimentation traffic via packing + prefetch.
"""

from __future__ import annotations

import random
import time
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple


# -------------------------
# Domain model (mirrors post nouns)
# -------------------------


@dataclass
class Campaign:
    campaign_id: int
    account_id: int
    daily_budget: float
    spend: float = 0.0


def compute_pacing_params(budget: float, spend: float, seconds_left: int) -> Dict[str, float]:
    """
    "Pacing library" placeholder (post: encapsulates pacing algorithms).
    Simple throttle based on remaining budget vs ideal spend rate.
    """
    remaining = max(budget - spend, 0.0)
    ideal_rate = budget / 86400.0
    target_rate = remaining / max(seconds_left, 1)
    throttle = min(1.0, target_rate / max(ideal_rate, 1e-9))
    return {"throttle": throttle, "remaining": remaining}


# -------------------------
# Simulated upstream dependencies
#   - Ads Database Service (budget)
#   - Live Spend Counter (spend)
# -------------------------


class AdsDB:
    def __init__(self, campaigns: Dict[int, Campaign], cpu_spin: int = 10):
        self.campaigns = campaigns
        self.cpu_spin = cpu_spin  # synthetic CPU to mimic remote call
        self.remote_reads = 0

    def get_budget(self, cid: int) -> float:
        self.remote_reads += 1
        for _ in range(self.cpu_spin):
            pass
        return self.campaigns[cid].daily_budget


class LiveSpendCounter:
    def __init__(self, campaigns: Dict[int, Campaign], cpu_spin: int = 10):
        self.campaigns = campaigns
        self.cpu_spin = cpu_spin
        self.remote_reads = 0

    def get_spend(self, cid: int) -> float:
        self.remote_reads += 1
        for _ in range(self.cpu_spin):
            pass
        return self.campaigns[cid].spend

    def add_spend(self, cid: int, amount: float) -> None:
        self.campaigns[cid].spend += amount


# -------------------------
# Redis-like storage + client-side cache
# (post: Redis storage + caching + prefetch)
# -------------------------


class RedisStore:
    def __init__(self):
        self.kv: Dict[str, object] = {}
        self.remote_reads = 0
        self.remote_writes = 0

    def get(self, key: str):
        self.remote_reads += 1
        return self.kv.get(key)

    def set(self, key: str, val: object) -> None:
        self.remote_writes += 1
        self.kv[key] = val


class LocalCache:
    def __init__(self):
        self.cache: Dict[object, object] = {}
        self.hits = 0
        self.misses = 0

    def get(self, k):
        if k in self.cache:
            self.hits += 1
            return self.cache[k]
        self.misses += 1
        return None

    def put(self, k, v) -> None:
        self.cache[k] = v

    def hit_rate(self) -> float:
        tot = self.hits + self.misses
        return self.hits / tot if tot else 0.0


# -------------------------
# Sharding (post: 24-way hashing on account_id; 3 instances per shard)
# -------------------------


def shard_id(account_id: int, num_shards: int = 24) -> int:
    return hash(account_id) % num_shards


# -------------------------
# Leader election + manual override (post: Zookeeper + manual switch)
# -------------------------


class ZooKeeperSim:
    """
    Toy leader election simulator.
    - normal mode: leader is replica 0
    - failures can be overridden manually to model runbook switches
    """

    def __init__(self):
        self.override_leader: Dict[int, Optional[int]] = {}  # shard -> replica_id or None

    def elect_leader(self, shard: int, replicas: int = 3) -> int:
        if shard in self.override_leader and self.override_leader[shard] is not None:
            return self.override_leader[shard]  # type: ignore[arg-type]
        return 0  # simplest "election" for the playground

    def set_manual_override(self, shard: int, leader_replica: Optional[int]) -> None:
        self.override_leader[shard] = leader_replica


# -------------------------
# Baseline: request-based pacing inside AdServer
# (post: Pacing Library runs for each ad request)
# -------------------------


def request_based_pacing(
    adsdb: AdsDB,
    spend: LiveSpendCounter,
    campaign_ids: List[int],
    num_requests: int,
) -> Dict[str, float]:
    t0 = time.perf_counter()
    for _ in range(num_requests):
        cid = random.choice(campaign_ids)
        spend.add_spend(cid, amount=0.01)  # assumption
        b = adsdb.get_budget(cid)
        s = spend.get_spend(cid)
        _ = compute_pacing_params(b, s, seconds_left=86400)
    t1 = time.perf_counter()
    return {
        "time_s": t1 - t0,
        "adsdb_reads": adsdb.remote_reads,
        "spend_reads": spend.remote_reads,
        "remote_ops": adsdb.remote_reads + spend.remote_reads,
    }


# -------------------------
# Improved: time-based pacing service
# (post: recompute every 10 seconds; publish to storage; others read)
# -------------------------


def time_based_pacing(
    adsdb: AdsDB,
    spend: LiveSpendCounter,
    store: RedisStore,
    campaigns: Dict[int, Campaign],
    recompute_interval_s: int,
    num_requests: int,
    window_s: int,
) -> Dict[str, float]:
    shards: Dict[int, List[int]] = {i: [] for i in range(24)}
    for cid, c in campaigns.items():
        shards[shard_id(c.account_id)].append(cid)

    zk = ZooKeeperSim()

    # generate requests with timestamps across the window (uniform for simplicity)
    reqs = [(random.random() * window_s, random.choice(list(campaigns.keys()))) for _ in range(num_requests)]
    reqs.sort()

    t0 = time.perf_counter()
    next_tick = 0.0
    idx = 0

    while idx < len(reqs):
        ts, cid = reqs[idx]

        # periodic recompute loop
        while next_tick <= ts:
            for sh, cids in shards.items():
                leader = zk.elect_leader(sh, replicas=3)
                for camp_id in cids:
                    b = adsdb.get_budget(camp_id)
                    s = spend.get_spend(camp_id)
                    params = compute_pacing_params(b, s, seconds_left=86400)
                    if leader == 0:
                        store.set(f"pacing:{camp_id}", params)
            next_tick += recompute_interval_s

        # ad request uses latest published params
        spend.add_spend(cid, amount=0.01)
        _ = store.get(f"pacing:{cid}")
        idx += 1

    t1 = time.perf_counter()

    return {
        "time_s": t1 - t0,
        "adsdb_reads": adsdb.remote_reads,
        "spend_reads": spend.remote_reads,
        "store_reads": store.remote_reads,
        "store_writes": store.remote_writes,
        "remote_ops": adsdb.remote_reads + spend.remote_reads + store.remote_reads + store.remote_writes,
    }


# -------------------------
# Storage optimization for experiment traffic
# (post: pack experiment data + scan + prefetch)
# -------------------------


class ExperimentStorageBaseline:
    """One key per (campaign, experiment)."""

    def __init__(self, redis: RedisStore):
        self.redis = redis

    def key(self, cid: int, exp: int) -> str:
        return f"exp:{cid}:{exp}"

    def write(self, cid: int, exp: int, val: dict) -> None:
        self.redis.set(self.key(cid, exp), val)

    def read(self, cid: int, exp: int) -> Optional[dict]:
        return self.redis.get(self.key(cid, exp))


class ExperimentStoragePacked:
    """One key per campaign holding all experiments."""

    def __init__(self, redis: RedisStore):
        self.redis = redis

    def key(self, cid: int) -> str:
        return f"expPacked:{cid}"

    def write_many(self, cid: int, exp_to_val: Dict[int, dict]) -> None:
        packed = sorted(exp_to_val.items(), key=lambda x: x[0])
        self.redis.set(self.key(cid), packed)

    def scan_all(self, cid: int) -> List[Tuple[int, dict]]:
        return self.redis.get(self.key(cid)) or []


def benchmark_experiment_reads(
    num_campaigns: int = 1000,
    experiments_per_campaign: int = 4,
    reads: int = 5000,
) -> Dict[str, float]:
    random.seed(0)

    # Baseline: one key per exp
    r1 = RedisStore()
    base = ExperimentStorageBaseline(r1)
    for cid in range(num_campaigns):
        for exp in range(experiments_per_campaign):
            base.write(cid, exp, {"exp": exp})

    cache1 = LocalCache()
    for _ in range(reads):
        cid = random.randrange(num_campaigns)
        exp = random.randrange(experiments_per_campaign)
        k = (cid, exp)
        v = cache1.get(k)
        if v is None:
            v = base.read(cid, exp)
            cache1.put(k, v)

    baseline_reads = r1.remote_reads

    # Improved: packed + scan + prefetch
    r2 = RedisStore()
    packed = ExperimentStoragePacked(r2)
    for cid in range(num_campaigns):
        packed.write_many(cid, {exp: {"exp": exp} for exp in range(experiments_per_campaign)})

    cache2 = LocalCache()
    for _ in range(reads):
        cid = random.randrange(num_campaigns)
        exp = random.randrange(experiments_per_campaign)
        k = (cid, exp)
        v = cache2.get(k)
        if v is None:
            items = packed.scan_all(cid)
            for e, val in items:
                cache2.put((cid, e), val)
            v = cache2.get(k)

    packed_reads = r2.remote_reads

    return {
        "baseline_remote_reads": baseline_reads,
        "packed_remote_reads": packed_reads,
        "reduction_pct": 100.0 * (1.0 - packed_reads / max(baseline_reads, 1)),
        "baseline_cache_hit_rate": 100.0 * cache1.hit_rate(),
        "packed_cache_hit_rate": 100.0 * cache2.hit_rate(),
    }


# -------------------------
# Runnable benchmark main
# -------------------------


def run_pacing_benchmark(num_campaigns: int, num_requests: int, window_s: int) -> Tuple[Dict[str, float], Dict[str, float]]:
    random.seed(1)

    campaigns = {
        cid: Campaign(campaign_id=cid, account_id=random.randrange(1_000_000), daily_budget=100.0)
        for cid in range(num_campaigns)
    }
    campaign_ids = list(campaigns.keys())

    a1_adsdb = AdsDB(campaigns, cpu_spin=10)
    a1_spend = LiveSpendCounter(campaigns, cpu_spin=10)
    baseline = request_based_pacing(a1_adsdb, a1_spend, campaign_ids, num_requests=num_requests)

    campaigns2 = {
        cid: Campaign(campaign_id=cid, account_id=random.randrange(1_000_000), daily_budget=100.0)
        for cid in range(num_campaigns)
    }
    a2_adsdb = AdsDB(campaigns2, cpu_spin=10)
    a2_spend = LiveSpendCounter(campaigns2, cpu_spin=10)
    store = RedisStore()
    improved = time_based_pacing(
        a2_adsdb,
        a2_spend,
        store,
        campaigns2,
        recompute_interval_s=10,  # from post
        num_requests=num_requests,
        window_s=window_s,  # assumption
    )

    return baseline, improved


def main() -> None:
    # Assumptions (not in post) to keep the playground small and fast
    num_campaigns = 1000
    num_requests = 5000
    window_s = 20

    print("== Benchmark A: request-based vs time-based pacing (illustrative) ==")
    baseline, improved = run_pacing_benchmark(num_campaigns, num_requests, window_s)

    print(f"baseline: time={baseline['time_s']:.4f}s, remote_ops={baseline['remote_ops']}")
    print(
        "improved: time="
        f"{improved['time_s']:.4f}s, "
        f"remote_ops={improved['remote_ops']} "
        f"(store_reads={improved['store_reads']}, store_writes={improved['store_writes']})"
    )
    print()

    print("== Benchmark B: experiment read-traffic optimization (illustrative) ==")
    exp = benchmark_experiment_reads(num_campaigns=1000, experiments_per_campaign=4, reads=5000)
    print(f"baseline_remote_reads={exp['baseline_remote_reads']}")
    print(f"packed_remote_reads={exp['packed_remote_reads']}")
    print(
        f"reduction={exp['reduction_pct']:.1f}%  "
        f"(cache_hit_rate baseline={exp['baseline_cache_hit_rate']:.1f}%, "
        f"packed={exp['packed_cache_hit_rate']:.1f}%)"
    )


if __name__ == "__main__":
    main()
