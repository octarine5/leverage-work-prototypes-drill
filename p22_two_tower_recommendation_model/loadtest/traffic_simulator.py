"""Realistic traffic simulator for p22-two-tower-recsys.

Differs from `locustfile.py` in three ways:
  1. Poisson arrivals (not closed-loop wait_time) — matches real internet traffic.
  2. Diurnal pattern — QPS rises and falls over a configurable cycle.
  3. Power-law user popularity + tail-payload clients — exposes cache-miss
     amplification and tail-latency behavior.

Usage:
    python traffic_simulator.py --host http://localhost:8080 \
        --base-qps 200 --peak-qps 2000 --cycle 600 --duration 1800

Outputs JSON-lines per request to stdout for ad-hoc analysis:
    {"t": 1.234, "method": "POST", "path": "/recommend", "status": 200, "latency_ms": 12.3, "user_id": 42}

This is *not* a unit test — it's an exploratory traffic generator.
Hook a Prometheus scrape onto the service while running and capture the dashboard.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import random
import sys
import time

import httpx

# ---- request mix (must match service interface in docs/DESIGN.md) ----

NUM_USERS = 10_000
TOP_K_CHOICES = [10, 20, 50]
TAIL_USER_FRACTION = 0.02  # 2% of requests use a "heavy" user with top_k=100
HEAVY_TOP_K = 100


def _zipf_user_id() -> int:
    """Power-law user distribution — a small fraction of users drive most traffic.

    Roughly: 20% of users drive ~80% of requests, which stresses the embedding
    cache the same way real workloads do.
    """
    # Zipf with s≈1.07 over [1, NUM_USERS]; bounded for speed.
    raw = int(random.paretovariate(1.16))
    return min(raw, NUM_USERS - 1)


def _pick_request() -> tuple[str, str, dict | None, int]:
    r = random.random()
    user_id = _zipf_user_id()
    if r < 0.95:
        top_k = HEAVY_TOP_K if random.random() < TAIL_USER_FRACTION else random.choice(TOP_K_CHOICES)
        return "POST", "/recommend", {"user_id": user_id, "top_k": top_k}, user_id
    elif r < 0.98:
        # synthesize a plausible click (request_id is best-effort; gateway tolerates it)
        return (
            "POST",
            "/click",
            {
                "request_id": f"sim-{random.randint(0, 10**12):012d}",
                "user_id": user_id,
                "item_id": random.randint(0, 100_000),
            },
            user_id,
        )
    else:
        return "GET", "/health", None, user_id


def _diurnal_qps(t: float, base: float, peak: float, cycle: float) -> float:
    """Sinusoidal QPS oscillating between base and peak over `cycle` seconds."""
    amp = (peak - base) / 2
    mid = base + amp
    return mid + amp * math.sin(2 * math.pi * t / cycle)


async def _fire(client: httpx.AsyncClient, host: str, t0: float) -> None:
    method, path, body, user_id = _pick_request()
    started = time.perf_counter()
    status = 0
    err = None
    try:
        resp = await client.request(method, f"{host}{path}", json=body, timeout=10.0)
        status = resp.status_code
    except Exception as e:  # noqa: BLE001
        status = -1
        err = str(e)[:200]
    latency_ms = (time.perf_counter() - started) * 1000
    record = {
        "t": round(time.time() - t0, 3),
        "method": method,
        "path": path,
        "status": status,
        "latency_ms": round(latency_ms, 2),
        "user_id": user_id,
    }
    if err is not None:
        record["error"] = err
    print(json.dumps(record), flush=True)


async def run(args: argparse.Namespace) -> None:
    t0 = time.time()
    end = t0 + args.duration
    limits = httpx.Limits(max_connections=args.concurrency, max_keepalive_connections=args.concurrency)
    async with httpx.AsyncClient(limits=limits) as client:
        next_fire = t0
        while time.time() < end:
            now = time.time()
            qps = _diurnal_qps(now - t0, args.base_qps, args.peak_qps, args.cycle)
            interval = random.expovariate(max(qps, 1e-3))  # Poisson inter-arrival
            next_fire += interval
            sleep_for = next_fire - time.time()
            if sleep_for > 0:
                await asyncio.sleep(sleep_for)
            asyncio.create_task(_fire(client, args.host, t0))
        # let in-flight finish
        await asyncio.sleep(2.0)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--host", default="http://localhost:8080")
    p.add_argument("--base-qps", type=float, default=200)
    p.add_argument("--peak-qps", type=float, default=2000)
    p.add_argument("--cycle", type=float, default=600, help="diurnal cycle seconds")
    p.add_argument("--duration", type=float, default=600, help="total seconds to run")
    p.add_argument("--concurrency", type=int, default=500)
    args = p.parse_args()
    try:
        asyncio.run(run(args))
    except KeyboardInterrupt:
        sys.exit(0)


if __name__ == "__main__":
    main()
