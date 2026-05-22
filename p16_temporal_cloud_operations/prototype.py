"""
Temporal-inspired durable execution playground for cloud-operation orchestration.

Run baseline vs durable runners to show how persisting workflow progress reduces
deployment failures from transient errors and crashes.
"""

from __future__ import annotations

import json
import os
import random
import time
from dataclasses import asdict, dataclass
from typing import List


# ----------------------------
# Data model
# ----------------------------


@dataclass(frozen=True)
class Step:
    name: str
    max_retries: int
    transient_failure_prob: float  # Assumption (not from the post excerpt)
    duration_ms: int  # Assumption (not from the post excerpt)

    def execute(self, rng: random.Random) -> None:
        """Simulate a cloud operation that can fail transiently."""
        # Sleep removed for benchmark speed; duration_ms is tracked conceptually only.
        if rng.random() < self.transient_failure_prob:
            raise TransientError(f"Transient failure in step={self.name}")


class TransientError(Exception):
    pass


class CrashError(Exception):
    """Simulated worker crash/restart."""


# ----------------------------
# Baseline: best-effort orchestration
# ----------------------------


def run_baseline(
    deployment_id: str,
    steps: List[Step],
    rng: random.Random,
    crash_prob_per_step: float,  # Assumption
) -> bool:
    """
    Baseline runner:
      - sequential steps
      - retry transient errors per-step
      - BUT: if a crash happens, we lose all progress and fail the deployment
        (simulates non-durable orchestration).
    """
    try:
        for step in steps:
            # crash injection BEFORE starting step
            if rng.random() < crash_prob_per_step:
                raise CrashError("worker crashed (baseline loses progress)")

            attempt = 0
            while True:
                try:
                    step.execute(rng)
                    break
                except TransientError:
                    attempt += 1
                    if attempt > step.max_retries:
                        return False
        return True
    except CrashError:
        return False


# ----------------------------
# Durable: minimal "workflow history"
# ----------------------------


@dataclass
class HistoryEvent:
    deployment_id: str
    step_index: int
    step_name: str
    attempt: int
    status: str  # "START" | "SUCCESS" | "TRANSIENT_FAIL" | "CRASH"
    t_ms: int


class HistoryStore:
    """
    Append-only JSONL file per deployment to mimic Temporal durability.
    """

    def __init__(self, root_dir: str = ".history"):
        self.root_dir = root_dir
        os.makedirs(root_dir, exist_ok=True)

    def _path(self, deployment_id: str) -> str:
        return os.path.join(self.root_dir, f"{deployment_id}.jsonl")

    def append(self, ev: HistoryEvent) -> None:
        with open(self._path(ev.deployment_id), "a", encoding="utf-8") as f:
            f.write(json.dumps(asdict(ev)) + "\n")

    def last_completed_step_index(self, deployment_id: str) -> int:
        """
        Returns the largest step_index with a SUCCESS status, else -1.
        """
        path = self._path(deployment_id)
        if not os.path.exists(path):
            return -1
        last = -1
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                ev = json.loads(line)
                if ev["status"] == "SUCCESS":
                    last = max(last, int(ev["step_index"]))
        return last


# ----------------------------
# Durable runner: resume from history
# ----------------------------


def run_durable(
    deployment_id: str,
    steps: List[Step],
    store: HistoryStore,
    rng: random.Random,
    crash_prob_per_step: float,  # Assumption
) -> bool:
    """
    Durable runner:
      - resumes from the last SUCCESS step
      - if crash occurs, caller can rerun run_durable() and it will pick up where it left off
    In this single-process benchmark we simulate that by catching CrashError and "restarting".
    """
    max_restarts = 10  # Assumption: cap restarts
    restarts = 0

    while restarts <= max_restarts:
        start_from = store.last_completed_step_index(deployment_id) + 1
        try:
            for i in range(start_from, len(steps)):
                step = steps[i]

                # crash injection BEFORE starting step
                if rng.random() < crash_prob_per_step:
                    store.append(
                        HistoryEvent(deployment_id, i, step.name, 0, "CRASH", now_ms())
                    )
                    raise CrashError("worker crashed (durable will resume)")

                attempt = 0
                store.append(
                    HistoryEvent(deployment_id, i, step.name, attempt, "START", now_ms())
                )
                while True:
                    try:
                        step.execute(rng)
                        store.append(
                            HistoryEvent(
                                deployment_id, i, step.name, attempt, "SUCCESS", now_ms()
                            )
                        )
                        break
                    except TransientError:
                        attempt += 1
                        store.append(
                            HistoryEvent(
                                deployment_id,
                                i,
                                step.name,
                                attempt,
                                "TRANSIENT_FAIL",
                                now_ms(),
                            )
                        )
                        if attempt > step.max_retries:
                            return False
            return True
        except CrashError:
            restarts += 1
            continue

    return False  # too many restarts


def now_ms() -> int:
    return int(time.time() * 1000)


# ----------------------------
# Benchmark harness
# ----------------------------


def benchmark(
    trials: int = 20000,
    seed: int = 7,
    k_steps: int = 6,  # Assumption
    transient_p: float = 0.01,  # Assumption
    max_retries: int = 2,  # Assumption
    crash_p: float = 0.003,  # Assumption
) -> None:
    rng = random.Random(seed)

    def make_steps() -> List[Step]:
        return [
            Step(
                name=f"op_{i}",
                max_retries=max_retries,
                transient_failure_prob=transient_p,
                duration_ms=10,
            )
            for i in range(k_steps)
        ]

    # Clean durable history (best-effort; unique deployment IDs prevent clashes).
    store = HistoryStore()

    baseline_fail = 0
    durable_fail = 0

    for t in range(trials):
        dep_id_base = f"dep_base_{seed}_{t}"
        dep_id_dur = f"dep_dur_{seed}_{t}"

        steps = make_steps()

        ok_base = run_baseline(dep_id_base, steps, rng, crash_p)
        if not ok_base:
            baseline_fail += 1

        ok_dur = run_durable(dep_id_dur, steps, store, rng, crash_p)
        if not ok_dur:
            durable_fail += 1

    baseline_rate = baseline_fail / trials
    durable_rate = durable_fail / trials

    print("=== Benchmark (Simulated/Illustrative) ===")
    print(
        f"trials={trials} steps={k_steps} transient_p={transient_p} crash_p={crash_p} max_retries={max_retries}"
    )
    print("")
    print("| Runner   | Failure rate |")
    print("|----------|--------------|")
    print(f"| Baseline | {baseline_rate:.6%} |")
    print(f"| Durable  | {durable_rate:.6%} |")
    if durable_rate > 0:
        print(f"\nDelta: {baseline_rate/durable_rate:.1f}x lower failure rate (illustrative)")
    else:
        print("\nDelta: Durable hit 0 failures in this run (illustrative)")


if __name__ == "__main__":
    benchmark()
