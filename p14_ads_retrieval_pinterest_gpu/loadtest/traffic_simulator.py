"""Realistic traffic simulator for p14-ads-retrieval-pinterest-gpu.

Differs from `locustfile.py` in three ways:
  1. Poisson arrivals (not closed-loop wait_time) — matches real internet traffic.
  2. Diurnal pattern — QPS rises and falls over a configurable cycle (mirrors ads-day curve).
  3. Tail clients — a small fraction request larger `k` (k=2000) and force freshness,
     exposing the GPU residual ANN path's tail latency.

Request mix mirrors `offline_ann_pinterest_ads_prototype.py`:
  - head_frac=0.6 → 60% use a known query_key (offline KV-hit path)
  - tail = vector-only requests (GPU residual ANN)
  - small slice forces freshness_required=true to always traverse the GPU path

Usage:
    python traffic_simulator.py --host http://localhost:8000 \
        --base-qps 20 --peak-qps 120 --cycle 300 --duration 600

Outputs JSON-lines per request to stdout for ad-hoc analysis:
    {"t": 1.234, "method": "POST", "path": "/retrieve", "status": 200,
     "latency_ms": 12.3, "served_path": "kv"}

This is *not* a unit test — it's an exploratory traffic generator.
Hook a Prometheus scrape onto the service while running and capture the dashboard.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import random
import sys
import time

import httpx

# ---- request mix (must match service interface in docs/DESIGN.md) ----

EMBEDDING_DIM = 96  # matches build_synthetic_world(dim=96) in the prototype
N_HEAD_QUERIES = 18_000  # head_frac=0.6 of 30k synthetic queries
MODEL_VERSION = os.environ.get("MODEL_VERSION", "v2026.05")


def _rand_vec(dim: int = EMBEDDING_DIM) -> list[float]:
    return [random.uniform(-1.0, 1.0) for _ in range(dim)]


def _kv_hit_body() -> dict:
    return {
        "query_key": random.randint(0, N_HEAD_QUERIES - 1),
        "k": 1000,
        "model_version": MODEL_VERSION,
        "freshness_required": False,
    }


def _gpu_ann_body() -> dict:
    return {
        "query_vec": _rand_vec(),
        "k": 1000,
        "model_version": MODEL_VERSION,
        "freshness_required": False,
    }


def _freshness_body() -> dict:
    return {
        "query_key": random.randint(0, N_HEAD_QUERIES - 1),
        "query_vec": _rand_vec(),
        "k": 1000,
        "model_version": MODEL_VERSION,
        "freshness_required": True,
    }


def _health_body() -> None:
    return None


REQUEST_MIX = [
    # weight, method, path, body_factory
    (60, "POST", "/retrieve", _kv_hit_body),
    (35, "POST", "/retrieve", _gpu_ann_body),
    ( 5, "POST", "/retrieve", _freshness_body),
    ( 1, "GET",  "/health",   _health_body),
]

TAIL_CLIENT_FRACTION = 0.02  # 2% of requests ask for k=2000 (max allowed)
TAIL_K = 2000


def _pick_request() -> tuple[str, str, dict | None]:
    weights = [w for w, *_ in REQUEST_MIX]
    method, path, body_factory = random.choices(
        [(m, p, b) for _w, m, p, b in REQUEST_MIX], weights=weights, k=1
    )[0]
    body = body_factory()
    if body is not None and random.random() < TAIL_CLIENT_FRACTION:
        body["k"] = TAIL_K
        body["freshness_required"] = True
    return method, path, body


def _diurnal_qps(t: float, base: float, peak: float, cycle: float) -> float:
    """Sinusoidal QPS oscillating between base and peak over `cycle` seconds."""
    amp = (peak - base) / 2
    mid = base + amp
    return mid + amp * math.sin(2 * math.pi * t / cycle)


async def _fire(client: httpx.AsyncClient, host: str, t0: float) -> None:
    method, path, body = _pick_request()
    started = time.perf_counter()
    status = 0
    served_path: str | None = None
    err: str | None = None
    try:
        resp = await client.request(method, f"{host}{path}", json=body, timeout=10.0)
        status = resp.status_code
        if status == 200 and path == "/retrieve":
            try:
                served_path = resp.json().get("path")
            except Exception:  # noqa: BLE001
                served_path = None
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
    }
    if served_path is not None:
        record["served_path"] = served_path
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
    p.add_argument("--host", default="http://localhost:8000")
    p.add_argument("--base-qps", type=float, default=20)
    p.add_argument("--peak-qps", type=float, default=120)
    p.add_argument("--cycle", type=float, default=300, help="diurnal cycle seconds")
    p.add_argument("--duration", type=float, default=600, help="total seconds to run")
    p.add_argument("--concurrency", type=int, default=200)
    args = p.parse_args()
    try:
        asyncio.run(run(args))
    except KeyboardInterrupt:
        sys.exit(0)


if __name__ == "__main__":
    main()
