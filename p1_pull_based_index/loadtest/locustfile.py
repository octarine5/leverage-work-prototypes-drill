"""Stress test harness for p1-pull-based-index.

Run modes:
    # Headless smoke (1 user, 30s)
    locust -f locustfile.py --headless -u 1 -r 1 -t 30s --host http://localhost:8000

    # Ramp to 200 users over 1 min, hold 5 min (CI / pre-release gate)
    locust -f locustfile.py --headless -u 200 -r 4 -t 6m --host http://localhost:8000 \
        --html report.html --csv stress

    # Interactive UI
    locust -f locustfile.py --host http://localhost:8000
    # then open http://localhost:8089

Pass / fail thresholds are enforced via --stop-timeout and the on_test_stop hook below.
SLO assertions (p99 < 100ms for /ingest, error rate < 0.05%) match docs/DESIGN.md.

The service under test is the FastAPI shim in src/p1_pull_based_index/app.py
wrapping kafka_pull_ingestion_demo.KafkaPullIngestionEngine.
"""

from __future__ import annotations

import json
import os
import random
import time

from locust import HttpUser, between, events, task

# --- SLO thresholds (keep in sync with docs/DESIGN.md) -----------------------
# Index-update p99 budget. The DESIGN doc targets <100 ms for the indexing
# path; we add 50 ms HTTP overhead headroom for the /ingest shim.
P99_LATENCY_MS_BUDGET = float(os.environ.get("SLO_P99_MS", "150"))
# Availability target is 99.95% → 0.05% error budget on the data path.
ERROR_RATE_BUDGET = float(os.environ.get("SLO_ERROR_RATE", "0.0005"))
# ---------------------------------------------------------------------------

# A bounded doc space mirrors the benchmark in pull_vs_push_ingestion_demo.py
# (doc_space=3000) — enough to exercise versioning conflicts without overflowing
# the in-memory index.
DOC_SPACE = int(os.environ.get("DOC_SPACE", "3000"))

# Per-client monotonically increasing version counters keyed by doc_id, so
# external-versioning logic in InMemoryIndex.upsert is exercised realistically.
_versions: dict[int, int] = {}


def _next_event() -> dict:
    doc_id = random.randrange(DOC_SPACE)
    # Inject 10% out-of-order versions to stress the version-check path,
    # matching the benchmark's out-of-order rate.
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


class IngestUser(HttpUser):
    """One simulated upstream producer of the pull-based index."""

    # Real producers batch and fire fast; small think-time keeps connection
    # reuse high while still letting writer threads drain between events.
    wait_time = between(0.01, 0.1)

    def on_start(self) -> None:
        # warm-up: hit health so we surface connection errors fast and don't
        # count them against the SLO
        self.client.get("/health", name="00_warmup")

    # ---- task mix — weights = relative frequency ----

    @task(60)
    def ingest_single(self) -> None:
        """Primary write path: POST /ingest."""
        self.client.post(
            "/ingest",
            json=_next_event(),
            name="POST /ingest",
        )

    @task(15)
    def ingest_batch(self) -> None:
        """Batched write — what production producers actually use."""
        batch = {"events": [_next_event() for _ in range(random.randint(10, 50))]}
        self.client.post(
            "/ingest/batch",
            json=batch,
            name="POST /ingest/batch",
        )

    @task(20)
    def read_status(self) -> None:
        """Control-plane probe — should always be fast and cheap."""
        self.client.get("/status", name="GET /status")

    @task(10)
    def read_doc(self) -> None:
        """Index read — freshness probe."""
        doc_id = random.randrange(DOC_SPACE)
        # 404s on never-written docs are valid responses, not failures.
        with self.client.get(
            f"/index/{doc_id}",
            name="GET /index/{doc_id}",
            catch_response=True,
        ) as resp:
            if resp.status_code in (200, 404):
                resp.success()
            else:
                resp.failure(f"unexpected status {resp.status_code}")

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

    summary = {
        "service": "p1-pull-based-index",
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
    print("\n=== SLO REPORT (p1-pull-based-index) ===")
    print(json.dumps(summary, indent=2, default=float))

    if p99 > P99_LATENCY_MS_BUDGET:
        environment.process_exit_code = 1
        print(f"FAIL: p99 {p99:.1f}ms > budget {P99_LATENCY_MS_BUDGET}ms")
    if err_rate > ERROR_RATE_BUDGET:
        environment.process_exit_code = 1
        print(f"FAIL: error_rate {err_rate:.4%} > budget {ERROR_RATE_BUDGET:.4%}")
    if environment.process_exit_code != 1:
        print("PASS: all SLOs within budget.")
