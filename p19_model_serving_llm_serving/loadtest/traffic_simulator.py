"""Realistic traffic simulator for p19-llm-serving.

Differs from `locustfile.py` in three ways:
  1. Poisson arrivals (not closed-loop wait_time) — matches real internet traffic.
  2. Diurnal pattern — QPS rises and falls over a configurable cycle.
  3. Tail clients — a small fraction send long-context (32k token) prompts, exposing TTFT tail.

Usage:
    python traffic_simulator.py --host http://localhost:8000 \
        --base-qps 50 --peak-qps 250 --cycle 600 --duration 1800

Outputs JSON-lines per request to stdout for ad-hoc analysis:
    {"t": 1.234, "method": "POST", "path": "/v1/chat/completions", "status": 200,
     "latency_ms": 412.5, "prompt_class": "medium", "stream": true, "ttft_ms": 187.2}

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

# ---- prompt corpus (mirrors docs/DESIGN.md interface contract) --------------

_PROMPTS_SHORT = [
    "What is the capital of France?",
    "Summarize Newton's third law.",
    "Two synonyms for 'rapid'.",
]
_PROMPTS_MEDIUM = [
    "Explain paged attention to a senior backend engineer in 4 sentences.",
    "Outline a runbook for KV cache OOM under spike traffic.",
    "Compare static vs continuous batching for LLM serving in three bullets.",
]
_PROMPTS_LONG_TAIL = [
    # ~32k token equivalent — repeated context to exercise long-prefill path
    ("Context: " + ("Lorem ipsum dolor sit amet. " * 4000) +
     "\n\nQuestion: summarize the key themes in this document."),
]

DEFAULT_MODEL = "stub-7b"


def _pick_prompt() -> tuple[str, str]:
    """Returns (prompt, prompt_class) following 70/25/5 mix."""
    r = random.random()
    if r < 0.70:
        return random.choice(_PROMPTS_SHORT), "short"
    if r < 0.95:
        return random.choice(_PROMPTS_MEDIUM), "medium"
    return random.choice(_PROMPTS_LONG_TAIL), "long"


# ---- request mix (must match service interface in docs/DESIGN.md) ----

def _chat_body(stream: bool) -> dict:
    prompt, prompt_class = _pick_prompt()
    return {
        "_meta": {"prompt_class": prompt_class},
        "model": DEFAULT_MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": random.choice([32, 64, 128, 256]),
        "temperature": 0.7,
        "stream": stream,
    }


def _embedding_body() -> dict:
    inputs = [random.choice(_PROMPTS_SHORT) for _ in range(random.choice([1, 4, 16]))]
    return {
        "_meta": {"prompt_class": "embedding"},
        "model": DEFAULT_MODEL,
        "input": inputs,
    }


REQUEST_MIX = [
    # weight, method, path, body_factory, stream
    (15, "POST", "/v1/chat/completions", lambda: _chat_body(False), False),
    ( 8, "POST", "/v1/chat/completions", lambda: _chat_body(True),  True),
    ( 3, "POST", "/v1/embeddings",       _embedding_body,           False),
    ( 2, "GET",  "/v1/models",           lambda: None,              False),
    ( 1, "GET",  "/health",              lambda: None,              False),
]

TAIL_CLIENT_FRACTION = 0.02  # 2% of requests carry long-context payload


def _pick_request() -> tuple[str, str, dict | None, bool]:
    weights = [w for w, *_ in REQUEST_MIX]
    method, path, body_factory, stream = random.choices(
        [(m, p, b, s) for _w, m, p, b, s in REQUEST_MIX], weights=weights, k=1
    )[0]
    body = body_factory()
    if body is not None and "messages" in body and random.random() < TAIL_CLIENT_FRACTION:
        body["messages"][0]["content"] = random.choice(_PROMPTS_LONG_TAIL)
        body["_meta"]["prompt_class"] = "long"
    return method, path, body, stream


def _diurnal_qps(t: float, base: float, peak: float, cycle: float) -> float:
    """Sinusoidal QPS oscillating between base and peak over `cycle` seconds."""
    amp = (peak - base) / 2
    mid = base + amp
    return mid + amp * math.sin(2 * math.pi * t / cycle)


async def _fire(client: httpx.AsyncClient, host: str, t0: float) -> None:
    method, path, body, stream = _pick_request()
    prompt_class = (body or {}).get("_meta", {}).get("prompt_class", "n/a") if body else "n/a"
    # Strip our private metadata before sending
    if body and "_meta" in body:
        body = {k: v for k, v in body.items() if k != "_meta"}

    started = time.perf_counter()
    ttft_ms: float | None = None
    status = 0
    err: str | None = None

    try:
        if stream:
            async with client.stream(
                method, f"{host}{path}", json=body, timeout=30.0
            ) as resp:
                status = resp.status_code
                async for _chunk in resp.aiter_lines():
                    if ttft_ms is None:
                        ttft_ms = (time.perf_counter() - started) * 1000
        else:
            resp = await client.request(method, f"{host}{path}", json=body, timeout=30.0)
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
        "prompt_class": prompt_class,
        "stream": stream,
    }
    if ttft_ms is not None:
        record["ttft_ms"] = round(ttft_ms, 2)
    if err:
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
            qps = _diurnal_qps(now - t0, args.base_qps, args.peak_qps, args.cycle)
            interval = random.expovariate(max(qps, 1e-3))  # Poisson inter-arrival
            next_fire += interval
            sleep_for = next_fire - time.time()
            if sleep_for > 0:
                await asyncio.sleep(sleep_for)
            asyncio.create_task(_fire(client, args.host, t0))
        # let in-flight finish
        await asyncio.sleep(5.0)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--host", default="http://localhost:8000")
    p.add_argument("--base-qps", type=float, default=20)
    p.add_argument("--peak-qps", type=float, default=100)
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
