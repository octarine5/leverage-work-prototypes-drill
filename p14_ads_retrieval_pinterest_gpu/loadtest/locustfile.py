"""Stress test harness for p14-ads-retrieval-pinterest-gpu.

Run modes:
    # Headless smoke (1 user, 30s)
    locust -f locustfile.py --headless -u 1 -r 1 -t 30s --host http://localhost:8000

    # Ramp to 200 users over 1 min, hold 5 min (CI / pre-release gate)
    locust -f locustfile.py --headless -u 200 -r 4 -t 6m --host http://localhost:8000 \
        --html report.html --csv stress

    # Interactive UI
    locust -f locustfile.py --host http://localhost:8000
    # then open http://localhost:8089

Pass / fail thresholds are enforced via the on_test_stop hook below.
SLO assertions (p99 < 50ms, error rate < 0.01%) match docs/DESIGN.md.

Traffic mix mirrors the prototype's head/tail split:
  - 60% requests use a known query_key (KV-hit path)
  - 35% requests submit a query_vec (GPU residual ANN path)
  - 5% requests force freshness_required=true (always GPU path)
"""

from __future__ import annotations

import json
import os
import random
import time

from locust import HttpUser, between, events, task

# --- SLO thresholds (keep in sync with docs/DESIGN.md) -----------------------
P99_LATENCY_MS_BUDGET = float(os.environ.get("SLO_P99_MS", "50"))
ERROR_RATE_BUDGET = float(os.environ.get("SLO_ERROR_RATE", "0.0001"))  # 99.99% avail
# ---------------------------------------------------------------------------

# Mirror the prototype's synthetic world dimensions.
EMBEDDING_DIM = 96
N_HEAD_QUERIES = 18_000  # head_frac=0.6 of 30k queries in build_synthetic_world
MODEL_VERSION = os.environ.get("MODEL_VERSION", "v2026.05")


def _rand_vec(dim: int = EMBEDDING_DIM) -> list[float]:
    # Random unit-ish vector; service normalizes on ingress, so direction only.
    return [random.uniform(-1.0, 1.0) for _ in range(dim)]


class RetrievalUser(HttpUser):
    """One simulated bidder client of the retrieval service."""

    # Bidder clients are tight: short, near-Poisson think time.
    wait_time = between(0.01, 0.1)

    def on_start(self) -> None:
        # warm-up: hit health so we surface connection errors fast and don't
        # count them against the SLO
        self.client.get("/health", name="00_warmup")

    # ---- task mix — weights = relative frequency ----

    @task(60)
    def kv_hit_path(self) -> None:
        """KV-hit retrieval — head query, no freshness requirement (60% of traffic)."""
        payload = {
            "query_key": random.randint(0, N_HEAD_QUERIES - 1),
            "k": 1000,
            "model_version": MODEL_VERSION,
            "freshness_required": False,
        }
        self.client.post("/retrieve", json=payload, name="POST /retrieve [kv]")

    @task(35)
    def gpu_ann_path(self) -> None:
        """GPU residual ANN — tail query with vector but no key (35% of traffic)."""
        payload = {
            "query_vec": _rand_vec(),
            "k": 1000,
            "model_version": MODEL_VERSION,
            "freshness_required": False,
        }
        self.client.post("/retrieve", json=payload, name="POST /retrieve [gpu_ann]")

    @task(5)
    def freshness_required(self) -> None:
        """Force GPU path regardless of KV hit — fresh-ads requirement (5% of traffic)."""
        payload = {
            "query_key": random.randint(0, N_HEAD_QUERIES - 1),
            "query_vec": _rand_vec(),
            "k": 1000,
            "model_version": MODEL_VERSION,
            "freshness_required": True,
        }
        self.client.post("/retrieve", json=payload, name="POST /retrieve [fresh]")

    @task(1)
    def health(self) -> None:
        # tiny background liveness probe so health surface is also stressed
        self.client.get("/health", name="GET /health")


# --- SLO assertion at end of test --------------------------------------------


@events.test_stop.add_listener
def _check_slo(environment, **_kwargs) -> None:
    stats = environment.runner.stats.total
    if stats.num_requests == 0:
        return

    p99 = stats.get_response_time_percentile(0.99) or 0
    err_rate = stats.num_failures / stats.num_requests

    summary = {
        "requests": stats.num_requests,
        "failures": stats.num_failures,
        "error_rate": err_rate,
        "p50_ms": stats.get_response_time_percentile(0.50),
        "p95_ms": stats.get_response_time_percentile(0.95),
        "p99_ms": p99,
        "rps": stats.total_rps,
        "slo_p99_budget_ms": P99_LATENCY_MS_BUDGET,
        "slo_error_budget": ERROR_RATE_BUDGET,
    }
    print("\n=== SLO REPORT ===")
    print(json.dumps(summary, indent=2, default=float))

    if p99 > P99_LATENCY_MS_BUDGET:
        environment.process_exit_code = 1
        print(f"FAIL: p99 {p99:.1f}ms > budget {P99_LATENCY_MS_BUDGET}ms")
    if err_rate > ERROR_RATE_BUDGET:
        environment.process_exit_code = 1
        print(f"FAIL: error_rate {err_rate:.4%} > budget {ERROR_RATE_BUDGET:.4%}")
    if environment.process_exit_code != 1:
        print("PASS: all SLOs within budget.")
