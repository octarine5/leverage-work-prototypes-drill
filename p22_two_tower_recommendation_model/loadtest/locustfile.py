"""Stress test harness for p22-two-tower-recsys.

Targets the gateway (port 8080). Mix is ~95% reads (/recommend), ~3% clicks
(feedback closure), ~2% /health.

Run modes:
    # Headless smoke (1 user, 30s)
    locust -f locustfile.py --headless -u 1 -r 1 -t 30s --host http://localhost:8080

    # Ramp to 200 users over 1 min, hold 5 min (CI / pre-release gate)
    locust -f locustfile.py --headless -u 200 -r 4 -t 6m --host http://localhost:8080 \
        --html report.html --csv stress

    # Interactive UI
    locust -f locustfile.py --host http://localhost:8080
    # then open http://localhost:8089

Pass / fail thresholds match docs/DESIGN.md:
    p99 < 80 ms end-to-end at the gateway, error rate < 0.05% (99.95% availability).
"""

from __future__ import annotations

import json
import os
import random
import time
import uuid

from locust import HttpUser, between, events, task

# --- SLO thresholds (keep in sync with docs/DESIGN.md) -----------------------
P99_LATENCY_MS_BUDGET = float(os.environ.get("SLO_P99_MS", "80"))
ERROR_RATE_BUDGET = float(os.environ.get("SLO_ERROR_RATE", "0.0005"))  # 99.95% avail
# ---------------------------------------------------------------------------

NUM_USERS = int(os.environ.get("SIM_USER_POOL", "10000"))
TOP_K_CHOICES = [10, 20, 50]


class RecommendationUser(HttpUser):
    """One simulated client of the recommendation gateway."""

    # Closed-loop think-time; the traffic_simulator.py is the Poisson generator.
    wait_time = between(0.05, 0.8)

    def on_start(self) -> None:
        # warm-up: confirm gateway is alive before counting against SLO
        self.client.get("/health", name="00_warmup")
        # carry a small history of request_ids to feed back as clicks
        self._recent_requests: list[tuple[str, int, list[int]]] = []

    # ---- task mix — weights = relative frequency ----

    @task(95)
    def recommend(self) -> None:
        """Primary read path — the /recommend pipeline."""
        payload = {
            "user_id": random.randint(0, NUM_USERS - 1),
            "top_k": random.choice(TOP_K_CHOICES),
        }
        with self.client.post(
            "/recommend",
            json=payload,
            name="POST /recommend",
            catch_response=True,
        ) as resp:
            if resp.status_code != 200:
                resp.failure(f"status={resp.status_code}")
                return
            try:
                data = resp.json()
                if not data.get("item_ids"):
                    resp.failure("empty item_ids")
                    return
                # remember this request so we can synthesize a click later
                self._recent_requests.append(
                    (data["request_id"], data["user_id"], data["item_ids"])
                )
                if len(self._recent_requests) > 32:
                    self._recent_requests.pop(0)
            except Exception as e:  # noqa: BLE001
                resp.failure(f"bad json: {e}")

    @task(3)
    def click(self) -> None:
        """Feedback loop — pick a recent request and click one of its items."""
        if not self._recent_requests:
            return
        req_id, uid, item_ids = random.choice(self._recent_requests)
        self.client.post(
            "/click",
            json={
                "request_id": req_id,
                "user_id": uid,
                "item_id": random.choice(item_ids),
            },
            name="POST /click",
        )

    @task(2)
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
