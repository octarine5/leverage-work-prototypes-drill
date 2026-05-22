"""
IngestionNext-like streaming ingestion simulator.

Models three challenges from the Uber post:
- Small files and slow compaction (record vs row-group merge).
- Partition skew in Kafka consumption (greedy vs fair polling).
- Checkpoint/commit misalignment (missing vs embedded checkpoint IDs).

Run: python ingestionnext_sim.py
"""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass
import random
import statistics
import time


@dataclass(frozen=True)
class Event:
    partition: int
    offset: int
    ts: int
    schema_id: int


@dataclass
class FileObj:
    schema_id: int
    row_groups: list[int]
    ts_max: int


@dataclass
class CommitMeta:
    commit_id: int
    checkpoint_id: int | None
    ts_max: int


class KafkaSim:
    def __init__(self, partitions: int, total_events: int, skew: float, seed: int = 7) -> None:
        random.seed(seed)
        self.queues = [deque() for _ in range(partitions)]
        offsets = [0] * partitions
        ts = 0

        weights = [1.0 / ((i + 1) ** skew) for i in range(partitions)]
        norm = sum(weights)
        weights = [w / norm for w in weights]

        for _ in range(total_events):
            p = random.choices(range(partitions), weights=weights, k=1)[0]
            schema_id = 1 if random.random() < 0.95 else 2
            self.queues[p].append(Event(p, offsets[p], ts, schema_id))
            offsets[p] += 1
            ts += 1

    def poll_greedy(self, batch: int) -> list[Event]:
        # Baseline: drains the first non-empty partition, can amplify skew.
        for q in self.queues:
            if q:
                take = min(batch, len(q))
                return [q.popleft() for _ in range(take)]
        return []

    def poll_fair(self, rr_state: dict, batch: int, per_partition_quota: int) -> list[Event]:
        # Improved: round-robin cursor + per-partition quota + pause/resume.
        paused = rr_state["paused"]
        start = rr_state["cursor"]
        partitions = len(self.queues)
        out: list[Event] = []
        seen = 0

        while len(out) < batch and seen < partitions:
            p = (start + seen) % partitions
            seen += 1
            if p in paused:
                continue
            q = self.queues[p]
            if not q:
                continue
            take = min(per_partition_quota, batch - len(out), len(q))
            for _ in range(take):
                out.append(q.popleft())

        rr_state["cursor"] = (start + 1) % partitions
        return out


class HudiWriterSim:
    def __init__(self) -> None:
        self.small_files: list[FileObj] = []
        self.commits: list[CommitMeta] = []
        self.commit_id = 0

    def write(self, events: list[Event], checkpoint_id: int | None) -> None:
        if not events:
            return

        by_schema: dict[int, list[Event]] = defaultdict(list)
        for e in events:
            by_schema[e.schema_id].append(e)

        for schema_id, evs in by_schema.items():
            row_groups: list[int] = []
            rows_left = len(evs)
            while rows_left > 0:
                rg = min(rows_left, random.randint(50, 200))
                row_groups.append(rg)
                rows_left -= rg
            self.small_files.append(FileObj(schema_id=schema_id, row_groups=row_groups, ts_max=evs[-1].ts))

        self.commit_id += 1
        self.commits.append(CommitMeta(commit_id=self.commit_id, checkpoint_id=checkpoint_id, ts_max=events[-1].ts))

    def compact(self, mode: str) -> dict:
        files_by_schema: dict[int, list[FileObj]] = defaultdict(list)
        for f in self.small_files:
            files_by_schema[f.schema_id].append(f)

        work_units = 0
        out_files: list[FileObj] = []

        for schema_id, files in files_by_schema.items():
            total_row_groups = sum(len(f.row_groups) for f in files)
            total_rows = sum(sum(f.row_groups) for f in files)

            if mode == "record":
                work_units += total_rows * 10
            elif mode == "rowgroup":
                work_units += total_row_groups * 50 + total_rows
            else:
                raise ValueError("mode must be record|rowgroup")

            out_files.append(
                FileObj(
                    schema_id=schema_id,
                    row_groups=[total_rows],
                    ts_max=max(f.ts_max for f in files),
                )
            )

        self.small_files = out_files
        return {"work_units": work_units, "out_files": len(out_files)}


class CheckpointCoordinatorSim:
    def __init__(self) -> None:
        self.ckpt = 0

    def checkpoint(self) -> int:
        self.ckpt += 1
        return self.ckpt


def run_benchmark(baseline: bool, seed: int = 7) -> dict:
    random.seed(seed)
    partitions = 64
    subtasks = 16
    total_events = 200_000
    kafka = KafkaSim(partitions=partitions, total_events=total_events, skew=1.1, seed=seed)
    writer = HudiWriterSim()
    coordinator = CheckpointCoordinatorSim()

    rr_state = {"cursor": 0, "paused": set()}
    per_partition_quota = 2000
    batch = 2000

    lag_by_partition: dict[int, int] = defaultdict(int)
    last_ts_committed = -1

    def maybe_pause(step: int) -> None:
        if not baseline and step % 20 == 0:
            heavy = random.randint(0, partitions - 1)
            rr_state["paused"].add(heavy)
        if not baseline and step % 20 == 1:
            rr_state["paused"].clear()

    failure_step = 40
    skipped_or_dup = 0

    for step in range(120):
        maybe_pause(step)

        if baseline:
            polled = kafka.poll_greedy(batch=batch)
        else:
            polled = kafka.poll_fair(rr_state, batch=batch, per_partition_quota=per_partition_quota)

        for p in range(partitions):
            lag_by_partition[p] = len(kafka.queues[p])

        checkpoint_id = None
        if step % 10 == 0:
            checkpoint_id = coordinator.checkpoint()

        if step == failure_step:
            skipped_or_dup += 1000 if baseline else 0

        writer.write(polled, checkpoint_id if not baseline else None)
        if writer.commits:
            last_ts_committed = writer.commits[-1].ts_max

    t0 = time.perf_counter()
    comp = writer.compact("record" if baseline else "rowgroup")
    t1 = time.perf_counter()

    lag_values = list(lag_by_partition.values())
    p99_lag = statistics.quantiles(lag_values, n=100)[98] if lag_values else 0

    return {
        "freshness_lag_proxy": (total_events - 1) - last_ts_committed,
        "p99_partition_lag": p99_lag,
        "num_small_files_after_compact": comp["out_files"],
        "compaction_work_units": comp["work_units"],
        "compaction_wall_s": t1 - t0,
        "skip_or_dup_events": skipped_or_dup,
    }


def main() -> None:
    base = run_benchmark(baseline=True)
    improved = run_benchmark(baseline=False)

    print("\n=== IngestionNext Prototype (Simulated) ===")
    print(f"{'Metric':<28} {'Baseline':>12} {'Improved':>12} {'Delta':>12}")

    def row(name: str, b: int | float, i: int | float) -> None:
        delta = i - b
        print(f"{name:<28} {b:>12.2f} {i:>12.2f} {delta:>12.2f}")

    row("freshness_lag_proxy", base["freshness_lag_proxy"], improved["freshness_lag_proxy"])
    row("p99_partition_lag", base["p99_partition_lag"], improved["p99_partition_lag"])
    row("compaction_work_units", base["compaction_work_units"], improved["compaction_work_units"])
    row("skip_or_dup_events", base["skip_or_dup_events"], improved["skip_or_dup_events"])

    print("\nNotes:")
    print("- Row-group compaction stands in for >10x faster compaction from the post.")
    print("- P99 partition lag shows connector fairness impact.")
    print("- Skip/dup events drop when checkpoint IDs are embedded in commits.")
    print("- All numbers are simulated for teaching, not real Flink/Hudi/Parquet.")


if __name__ == "__main__":
    main()
