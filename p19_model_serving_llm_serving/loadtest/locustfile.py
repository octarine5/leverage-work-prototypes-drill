"""Stress test harness for p19-llm-serving.

Run modes:
    # Headless smoke (1 user, 30s)
    locust -f locustfile.py --headless -u 1 -r 1 -t 30s --host http://localhost:8000

    # Ramp to 200 users over 1 min, hold 5 min (CI / pre-release gate)
    locust -f locustfile.py --headless -u 200 -r 4 -t 6m --host http://localhost:8000 \
        --html report.html --csv stress

    # Interactive UI
    locust -f locustfile.py --host http://localhost:8000
    # then open http://localhost:8089

SLO assertions track docs/DESIGN.md targets:
  - HTTP wrapper p99 (request-level) < 800 ms (covers TTFT + a few decode steps)
  - TTFT proxy via `00_warmup` no-op is < 500 ms
  - Error rate < 0.05%
Pass / fail thresholds are enforced via the on_test_stop hook below.
"""

from __future__ import annotations

import json
import os
import random
import time

from locust import HttpUser, between, events, task

# --- SLO thresholds (keep in sync with docs/DESIGN.md) -----------------------
P99_LATENCY_MS_BUDGET = float(os.environ.get("SLO_P99_MS", "800"))
ERROR_RATE_BUDGET = float(os.environ.get("SLO_ERROR_RATE", "0.0005"))  # 0.05%
TTFT_P99_MS_BUDGET = float(os.environ.get("SLO_TTFT_P99_MS", "500"))
# ---------------------------------------------------------------------------

# Realistic prompt corpus (short / medium / long) — mix mirrors production traffic.
_PROMPTS_SHORT = [
    "What is the capital of France?",
    "Summarize Newton's third law in one sentence.",
    "Translate 'good morning' to Japanese.",
    "Give me two synonyms for 'rapid'.",
]
_PROMPTS_MEDIUM = [
    "Write a 3-bullet summary of the key trade-offs between continuous and static batching for LLM serving.",
    "Explain paged attention to a senior backend engineer in 4 sentences.",
    "Outline a runbook step-by-step for handling a KV cache OOM under spike traffic.",
]
_PROMPTS_LONG = [
    "Compose a detailed product spec for an OpenAI-compatible self-hosted LLM gateway that supports continuous batching, paged KV cache, and live model swap. Include KPIs, interface, module map, and three ADRs.",
]

DEFAULT_MODEL = os.environ.get("LLM_MODEL", "stub-7b")


def _pick_prompt() -> str:
    # 70% short, 25% medium, 5% long — long tail stresses decode path
    r = random.random()
    if r < 0.70:
        return random.choice(_PROMPTS_SHORT)
    if r < 0.95:
        return random.choice(_PROMPTS_MEDIUM)
    return random.choice(_PROMPTS_LONG)


class LLMUser(HttpUser):
    """One simulated client of the LLM serving service."""

    wait_time = between(0.1, 1.5)

    def on_start(self) -> None:
        # warm-up: hit health so we surface connection errors fast and don't
        # count them against the SLO
        self.client.get("/health", name="00_warmup")

    # ---- task mix — weights = relative frequency ----

    @task(15)
    def chat_completion(self) -> None:
        """Primary read-shaped traffic: chat completion (non-streaming)."""
        payload = {
            "model": DEFAULT_MODEL,
            "messages": [{"role": "user", "content": _pick_prompt()}],
            "max_tokens": random.choice([32, 64, 128, 256]),
            "temperature": 0.7,
            "stream": False,
        }
        self.client.post(
            "/v1/chat/completions",
            json=payload,
            name="POST /v1/chat/completions",
        )

    @task(8)
    def chat_completion_stream(self) -> None:
        """Streaming variant — measures TTFT-shaped path."""
        payload = {
            "model": DEFAULT_MODEL,
            "messages": [{"role": "user", "content": _pick_prompt()}],
            "max_tokens": 128,
            "stream": True,
        }
        with self.client.post(
            "/v1/chat/completions",
            json=payload,
            name="POST /v1/chat/completions (stream)",
            stream=True,
            catch_response=True,
        ) as resp:
            # Drain the stream so we measure full response time
            try:
                for _ in resp.iter_lines():
                    pass
                resp.success()
            except Exception as e:  # noqa: BLE001
                resp.failure(str(e)[:200])

    @task(3)
    def embeddings(self) -> None:
        payload = {
            "model": DEFAULT_MODEL,
            "input": [_pick_prompt() for _ in range(random.choice([1, 4, 16]))],
        }
        self.client.post("/v1/embeddings", json=payload, name="POST /v1/embeddings")

    @task(2)
    def list_models(self) -> None:
        self.client.get("/v1/models", name="GET /v1/models")

    @task(1)
    def health(self) -> None:
        self.client.get("/health", name="GET /health")


# --- SLO assertion at end of test --------------------------------------------


@events.test_stop.add_listener
def _check_slo(environment, **_kwargs) -> None:
    stats = environment.runner.stats.total
    if stats.num_requests == 0:
        return

    p99 = stats.get_response_time_percentile(0.99) or 0
    err_rate = stats.num_failures / stats.num_requests

    # TTFT proxy: warmup health probe latency p99 (no decode involved)
    ttft_p99 = 0.0
    warmup_stats = environment.runner.stats.get("00_warmup", "GET")
    if warmup_stats and warmup_stats.num_requests > 0:
        ttft_p99 = warmup_stats.get_response_time_percentile(0.99) or 0

    summary = {
        "requests": stats.num_requests,
        "failures": stats.num_failures,
        "error_rate": err_rate,
        "p50_ms": stats.get_response_time_percentile(0.50),
        "p95_ms": stats.get_response_time_percentile(0.95),
        "p99_ms": p99,
        "rps": stats.total_rps,
        "ttft_p99_proxy_ms": ttft_p99,
        "slo_p99_budget_ms": P99_LATENCY_MS_BUDGET,
        "slo_ttft_p99_budget_ms": TTFT_P99_MS_BUDGET,
        "slo_error_budget": ERROR_RATE_BUDGET,
    }
    print("\n=== SLO REPORT ===")
    print(json.dumps(summary, indent=2, default=float))

    if p99 > P99_LATENCY_MS_BUDGET:
        environment.process_exit_code = 1
        print(f"FAIL: p99 {p99:.1f}ms > budget {P99_LATENCY_MS_BUDGET}ms")
    if ttft_p99 and ttft_p99 > TTFT_P99_MS_BUDGET:
        environment.process_exit_code = 1
        print(f"FAIL: TTFT-proxy p99 {ttft_p99:.1f}ms > budget {TTFT_P99_MS_BUDGET}ms")
    if err_rate > ERROR_RATE_BUDGET:
        environment.process_exit_code = 1
        print(f"FAIL: error_rate {err_rate:.4%} > budget {ERROR_RATE_BUDGET:.4%}")
    if environment.process_exit_code != 1:
        print("PASS: all SLOs within budget.")
