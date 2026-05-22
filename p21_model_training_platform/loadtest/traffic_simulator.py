"""Realistic traffic simulator for p21-model-training-platform.

Differs from `locustfile.py` in three ways:
  1. Poisson arrivals (not closed-loop wait_time) — matches real internet traffic.
  2. Diurnal pattern — QPS rises and falls over a configurable cycle.
  3. Tail clients — a small fraction send 10× larger payloads, exposing tail latency
     (in this drill: larger base64 PNGs to /predict).

Usage:
    python loadtest/traffic_simulator.py --host http://localhost:8000 \
        --base-qps 20 --peak-qps 80 --cycle 600 --duration 1800

Outputs JSON-lines per request to stdout for ad-hoc analysis:
    {"t": 1.234, "method": "POST", "path": "/api/v1/deployment/predict", "status": 200, "latency_ms": 12.3}

This is *not* a unit test — it's an exploratory traffic generator. Run it
against a stack that has Prometheus scraping enabled to capture the dashboard.

Pre-run setup (warm IDs):
    export DEPLOYED_MODEL_ID=...        # from `platform deploy export ...`
    export TEACHER_RUN_ID=...
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import io
import json
import math
import os
import random
import sys
import time

import httpx

# ---- request mix (must match service interface in docs/DESIGN.md) ----

DEPLOYED_MODEL_ID = os.environ.get("DEPLOYED_MODEL_ID", "missing-deployed-model-id")
TEACHER_RUN_ID = os.environ.get("TEACHER_RUN_ID", "missing-teacher-run-id")


def _mnist_b64(tail: bool = False) -> str:
    """Generate a tiny PNG payload. If tail, 10× larger by upscaling."""
    try:
        from PIL import Image
        import numpy as np
        side = 280 if tail else 28
        arr = (np.random.rand(side, side) * 30).astype("uint8")
        img = Image.fromarray(arr, mode="L")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        return base64.b64encode(b"\x89PNG\r\n\x1a\n").decode("ascii")


def _train_payload() -> dict:
    return {
        "model_type": random.choice(["teacher", "student"]),
        "epochs": 1,
        "lr": 1e-3,
        "batch_size": 64,
        "distributed": False,
    }


def _predict_payload(tail: bool = False) -> dict:
    return {
        "deployed_model_id": DEPLOYED_MODEL_ID,
        "image_b64": _mnist_b64(tail=tail),
    }


# weight, method, path, body_factory(tail) -> dict | None
REQUEST_MIX = [
    (20, "GET",  "/api/v1/architecture/runs",   lambda _t: None),
    (15, "GET",  "/api/v1/architecture/models", lambda _t: None),
    (10, "GET",  "/api/v1/deployment/models",   lambda _t: None),
    (10, "GET",  "/api/v1/data/status",         lambda _t: None),
    (15, "POST", "/api/v1/deployment/predict",  lambda t: _predict_payload(tail=t)),
    ( 2, "POST", "/api/v1/architecture/train",  lambda _t: _train_payload()),
    ( 1, "GET",  "/health",                     lambda _t: None),
]

TAIL_CLIENT_FRACTION = 0.02  # 2% of requests carry 10× payload
TAIL_PAYLOAD_MULTIPLIER = 10


def _pick_request() -> tuple[str, str, dict | None]:
    weights = [w for w, *_ in REQUEST_MIX]
    method, path, body_factory = random.choices(
        [(m, p, b) for _w, m, p, b in REQUEST_MIX], weights=weights, k=1
    )[0]
    is_tail = random.random() < TAIL_CLIENT_FRACTION
    body = body_factory(is_tail)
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
    if status == -1:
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
    p.add_argument("--peak-qps", type=float, default=80)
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
