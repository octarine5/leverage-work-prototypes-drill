"""Realistic traffic simulator for p1-pull-based-index.

Differs from `locustfile.py` in three ways:
  1. Poisson arrivals (not closed-loop wait_time) — matches real producer behavior.
  2. Diurnal pattern — QPS rises and falls over a configurable cycle.
  3. Spike injector — every `spike_period` seconds, fire a 5× burst lasting `spike_dur`
     seconds. This is the workload that breaks push-based indexing; the pull path
     should absorb it as lag, not drops.

Usage:
    python traffic_simulator.py --host http://localhost:8000 \
        --base-qps 100 --peak-qps 500 --cycle 600 --duration 1800 \
        --spike-period 120 --spike-dur 10

Outputs JSON-lines per request to stdout for ad-hoc analysis:
    {"t": 1.234, "method": "POST", "path": "/ingest", "status": 200, "latency_ms": 12.3}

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

DOC_SPACE = 3000
_versions: dict[int, int] = {}


def _next_event() -> dict:
    doc_id = random.randrange(DOC_SPACE)
    if random.random() < 0.1 and _versions.get(doc_id, 0) > 0:
        version = _versions[doc_id] - 1
    else:
        _versions[doc_id] = _versions.get(doc_id, 0) + 1
        version = _versions[doc_id]
    return {
        "doc_id": doc_id,
        "version": version,
        "payload": f"v{version}-{random.randint(0, 10**6)}",
        "produced_ts": time.time(),
    }


def _batch_body() -> dict:
    return {"events": [_next_event() for _ in range(random.randint(10, 50))]}


REQUEST_MIX = [
    # weight, method, path, body_factory
    (60, "POST", "/ingest",       _next_event),
    (15, "POST", "/ingest/batch", _batch_body),
    (20, "GET",  "/status",       lambda: None),
    (10, "GET",  "/index/0",      lambda: None),  # path rewritten per-request below
    ( 1, "GET",  "/health",       lambda: None),
]


def _pick_request() -> tuple[str, str, dict | None]:
    weights = [w for w, *_ in REQUEST_MIX]
    method, path, body_factory = random.choices(
        [(m, p, b) for _w, m, p, b in REQUEST_MIX], weights=weights, k=1
    )[0]
    if path == "/index/0":
        path = f"/index/{random.randrange(DOC_SPACE)}"
    body = body_factory()
    return method, path, body


def _diurnal_qps(t: float, base: float, peak: float, cycle: float) -> float:
    """Sinusoidal QPS oscillating between base and peak over `cycle` seconds."""
    amp = (peak - base) / 2
    mid = base + amp
    return mid + amp * math.sin(2 * math.pi * t / cycle)


def _spike_multiplier(t: float, spike_period: float, spike_dur: float) -> float:
    """Returns 5.0 during a spike window, 1.0 otherwise. Models the exact
    bursty-producer pattern that the pull-based design is built to absorb."""
    if spike_period <= 0:
        return 1.0
    phase = t % spike_period
    return 5.0 if phase < spike_dur else 1.0


async def _fire(client: httpx.AsyncClient, host: str, t0: float) -> None:
    method, path, body = _pick_request()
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
    }
    if err is not None:
        record["error"] = err
    print(json.dumps(record), flush=True)


async def run(args: argparse.Namespace) -> None:
    t0 = time.time()
    end = t0 + args.duration
    limits = httpx.Limits(
        max_connections=args.concurrency,
        max_keepalive_connections=args.concurrency,
    )
    async with httpx.AsyncClient(limits=limits) as client:
        next_fire = t0
        while time.time() < end:
            now = time.time()
            t = now - t0
            qps = _diurnal_qps(t, args.base_qps, args.peak_qps, args.cycle)
            qps *= _spike_multiplier(t, args.spike_period, args.spike_dur)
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
    p.add_argument("--base-qps", type=float, default=50, help="trough QPS")
    p.add_argument("--peak-qps", type=float, default=250, help="diurnal peak QPS")
    p.add_argument("--cycle", type=float, default=300, help="diurnal cycle seconds")
    p.add_argument("--duration", type=float, default=600, help="total seconds to run")
    p.add_argument("--concurrency", type=int, default=200)
    p.add_argument(
        "--spike-period",
        type=float,
        default=120,
        help="seconds between traffic spikes; 0 disables spikes",
    )
    p.add_argument(
        "--spike-dur",
        type=float,
        default=10,
        help="seconds each spike lasts (5× the current QPS)",
    )
    args = p.parse_args()
    try:
        asyncio.run(run(args))
    except KeyboardInterrupt:
        sys.exit(0)


if __name__ == "__main__":
    main()
