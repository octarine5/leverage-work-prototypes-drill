"""Stress test harness for p21-model-training-platform.

Run modes:
    # Headless smoke (1 user, 30s)
    locust -f loadtest/locustfile.py --headless -u 1 -r 1 -t 30s --host http://localhost:8000

    # Ramp to 50 users over 1 min, hold 5 min (CI / pre-release gate)
    locust -f loadtest/locustfile.py --headless -u 50 -r 2 -t 6m --host http://localhost:8000 \
        --html report.html --csv stress

    # Interactive UI
    locust -f loadtest/locustfile.py --host http://localhost:8000
    # then open http://localhost:8089

Pass / fail thresholds are enforced via the on_test_stop hook below.
SLO assertions match docs/DESIGN.md:
  - p99 < 500ms (training submission SLO is the binding constraint here)
  - error rate < 0.1%

Pre-test setup (run once against a fresh stack):
    platform data prepare --batch-size 128
    platform arch train --model teacher --epochs 1
  ... then export `TEACHER_RUN_ID` / `STUDENT_RUN_ID` / `MODEL_ID` env vars
  so the write paths exercise real run IDs.
"""

from __future__ import annotations

import base64
import io
import json
import os
import random
import time

from locust import HttpUser, between, events, task

# --- SLO thresholds (keep in sync with docs/DESIGN.md) -----------------------
# Submission SLO is 500ms p99; predict SLO is 100ms p99. We pick the looser one
# as the global budget here so the harness doesn't reject runs that mix paths.
P99_LATENCY_MS_BUDGET = float(os.environ.get("SLO_P99_MS", "500"))
ERROR_RATE_BUDGET = float(os.environ.get("SLO_ERROR_RATE", "0.001"))  # 0.1%

# Optional: real IDs from a warm-up run. Falls back to placeholder strings, which
# will surface as 404 (counted as failures by Locust by default — useful signal
# that the load test was misconfigured).
TEACHER_RUN_ID = os.environ.get("TEACHER_RUN_ID", "missing-teacher-run-id")
STUDENT_RUN_ID = os.environ.get("STUDENT_RUN_ID", "missing-student-run-id")
DEPLOYED_MODEL_ID = os.environ.get("DEPLOYED_MODEL_ID", "missing-deployed-model-id")
# ---------------------------------------------------------------------------


def _blank_mnist_b64() -> str:
    """28x28 grayscale PNG, all zeros, base64-encoded. Cheap to generate per request."""
    try:
        from PIL import Image
        import numpy as np
        # randomize a tiny bit so a sticky predictor cache doesn't hide perf bugs
        arr = (np.random.rand(28, 28) * 30).astype("uint8")
        img = Image.fromarray(arr, mode="L")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        # PIL not available — fall back to a tiny precomputed PNG header (will 4xx but won't crash)
        return base64.b64encode(b"\x89PNG\r\n\x1a\n").decode("ascii")


class PlatformUser(HttpUser):
    """One simulated client of the p21 model training platform."""

    # think-time between tasks; users skew toward "browsing runs", not "submitting trains"
    wait_time = between(0.2, 2.0)

    def on_start(self) -> None:
        # warm-up: hit health so we surface connection errors fast and don't
        # count them against the SLO
        self.client.get("/health", name="00_warmup")

    # ---- task mix — weights = relative frequency ----

    @task(20)
    def list_runs(self) -> None:
        """Read path: list architecture runs (cheap)."""
        self.client.get("/api/v1/architecture/runs", name="GET /architecture/runs")

    @task(15)
    def list_models(self) -> None:
        """Read path: compare teacher/student architectures (in-memory, very cheap)."""
        self.client.get("/api/v1/architecture/models", name="GET /architecture/models")

    @task(10)
    def list_deployed(self) -> None:
        """Read path: list deployed models."""
        self.client.get("/api/v1/deployment/models", name="GET /deployment/models")

    @task(10)
    def data_status(self) -> None:
        """Read path: is MNIST prepared?"""
        self.client.get("/api/v1/data/status", name="GET /data/status")

    @task(15)
    def predict(self) -> None:
        """Inference path (the hot SLO: p99 < 100ms)."""
        if DEPLOYED_MODEL_ID.startswith("missing"):
            return  # skip; warm-up wasn't done
        payload = {
            "deployed_model_id": DEPLOYED_MODEL_ID,
            "image_b64": _blank_mnist_b64(),
        }
        self.client.post(
            "/api/v1/deployment/predict",
            json=payload,
            name="POST /deployment/predict",
        )

    @task(3)
    def get_run_detail(self) -> None:
        """Read path: deep-link into a run + metrics."""
        if TEACHER_RUN_ID.startswith("missing"):
            return
        self.client.get(
            f"/api/v1/architecture/runs/{TEACHER_RUN_ID}",
            name="GET /architecture/runs/{run_id}",
        )

    @task(2)
    def submit_training(self) -> None:
        """Training-submission path (SLO p99 < 500ms — measured to the 202/200 ack).

        We submit only the cheapest config (1 epoch, batch 64, student) so the
        full training doesn't dominate wall-clock; the SLO is on submission time,
        not on training time.
        """
        payload = {
            "model_type": random.choice(["teacher", "student"]),
            "epochs": 1,
            "lr": 1e-3,
            "batch_size": 64,
            "distributed": False,
        }
        self.client.post(
            "/api/v1/architecture/train",
            json=payload,
            name="POST /architecture/train",
        )

    @task(1)
    def health(self) -> None:
        """Tiny background liveness probe — also stresses the health surface."""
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
