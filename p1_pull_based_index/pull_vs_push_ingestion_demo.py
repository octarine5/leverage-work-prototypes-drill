# pull_vs_push_ingestion_demo.py
# Learning prototype of pull-based ingestion vs push baseline.
# Models:
# - Push: client-sent writes, hot-path translog/sync replication overhead, drops under spikes.
# - Pull: partitioned log (Kafka-like) → poller → bounded queues (backpressure) → writer threads → ingestion engine.
# - Safe checkpoint (batchStartPointer) = min processed offset across writers for recovery.
# - External versioning guards against out-of-order updates.

from __future__ import annotations

import queue
import random
import threading
import time
from dataclasses import dataclass
from typing import Dict, List, Tuple


@dataclass
class Event:
    doc_id: int
    version: int
    payload: str
    produced_ts: float
    offset: int = -1
    partition: int = -1


class PartitionLog:
    """Kafka-like durable log (per-partition append-only list)."""

    def __init__(self, partitions: int):
        self.partitions = partitions
        self.logs: List[List[Event]] = [[] for _ in range(partitions)]
        self.locks = [threading.Lock() for _ in range(partitions)]
        self.conds = [threading.Condition(self.locks[i]) for i in range(partitions)]

    def append(self, e: Event) -> Tuple[int, int]:
        p = e.doc_id % self.partitions  # shard↔partition 1:1 mapping
        with self.conds[p]:
            off = len(self.logs[p])
            e.partition = p
            e.offset = off
            self.logs[p].append(e)
            self.conds[p].notify_all()
            return p, off

    def poll(self, p: int, offset: int, max_records: int) -> List[Event]:
        with self.conds[p]:
            if offset >= len(self.logs[p]):
                self.conds[p].wait(timeout=0.01)
            end = min(len(self.logs[p]), offset + max_records)
            return list(self.logs[p][offset:end])


class InMemoryIndex:
    """Represents indexed state; applies external versioning."""

    def __init__(self):
        self.store: Dict[int, Tuple[int, str]] = {}
        self.lock = threading.Lock()

    def upsert(self, doc_id: int, version: int, payload: str) -> bool:
        with self.lock:
            cur = self.store.get(doc_id)
            if cur is None or version >= cur[0]:  # external versioning
                self.store[doc_id] = (version, payload)
                return True
            return False

    def size(self) -> int:
        with self.lock:
            return len(self.store)


class PullIngestionEngine:
    """
    Pull-based ingestion:
      StreamConsumer(poller) -> BlockingQueue(partitioned) -> WriterThreads -> IngestionEngine(upsert)
    batchStartPointer is modeled as safe checkpoint: min processed offset across writer threads.
    """

    def __init__(
        self,
        log: PartitionLog,
        partitions: int,
        writer_partitions: int = 4,
        queue_max: int = 800,
        max_poll: int = 200,
        commit_interval_s: float = 0.05,
    ):
        self.log = log
        self.partitions = partitions
        self.writer_partitions = writer_partitions
        self.queues = [queue.Queue(maxsize=queue_max) for _ in range(writer_partitions)]
        self.index = InMemoryIndex()
        self.max_poll = max_poll
        self.commit_interval_s = commit_interval_s

        self.stop_evt = threading.Event()
        self.consumer_offsets = [0] * partitions
        self.writer_last_offsets = [-1] * writer_partitions
        self.batchStartPointer = 0

        self.processed = 0
        self.applied = 0
        self.latencies: List[float] = []
        self._lock = threading.Lock()

    def start(self) -> None:
        self.threads: List[threading.Thread] = []
        for p in range(self.partitions):
            t = threading.Thread(target=self._consumer_loop, args=(p,), daemon=True)
            t.start()
            self.threads.append(t)

        for w in range(self.writer_partitions):
            t = threading.Thread(target=self._writer_loop, args=(w,), daemon=True)
            t.start()
            self.threads.append(t)

        t = threading.Thread(target=self._commit_loop, daemon=True)
        t.start()
        self.threads.append(t)

    def stop(self) -> None:
        self.stop_evt.set()
        for t in self.threads:
            t.join(timeout=0.2)

    def lag(self) -> int:
        produced = sum(len(self.log.logs[p]) for p in range(self.partitions))
        consumed = sum(self.consumer_offsets)
        return produced - consumed

    def _consumer_loop(self, p: int) -> None:
        while not self.stop_evt.is_set():
            batch = self.log.poll(p, self.consumer_offsets[p], self.max_poll)
            if not batch:
                continue
            for e in batch:
                q = self.queues[e.doc_id % self.writer_partitions]
                q.put(e)  # bounded queue provides backpressure to poller
                self.consumer_offsets[p] = e.offset + 1

    def _writer_loop(self, w: int) -> None:
        q = self.queues[w]
        while not self.stop_evt.is_set():
            try:
                e = q.get(timeout=0.05)
            except queue.Empty:
                continue

            applied = self.index.upsert(e.doc_id, e.version, e.payload)
            now = time.perf_counter()

            with self._lock:
                self.processed += 1
                if applied:
                    self.applied += 1
                self.latencies.append(now - e.produced_ts)
                self.writer_last_offsets[w] = max(self.writer_last_offsets[w], e.offset)

            q.task_done()

    def _commit_loop(self) -> None:
        while not self.stop_evt.is_set():
            time.sleep(self.commit_interval_s)
            with self._lock:
                mins = [o for o in self.writer_last_offsets if o >= 0]
                if mins:
                    # Safe checkpoint analogous to batchStartPointer
                    self.batchStartPointer = min(mins)


class PushIndexerBaseline:
    """
    Push-based ingestion baseline:
    - Clients send directly.
    - Under spikes, capacity is exceeded -> drops.
    - Simulates translog + sync replication overhead via sleeps.
    """

    def __init__(self, capacity: int = 20, io_cost_s: float = 0.003):
        self.capacity = capacity
        self.io_cost_s = io_cost_s
        self.inflight = 0
        self.lock = threading.Lock()
        self.dropped = 0
        self.latencies: List[float] = []
        self.index = InMemoryIndex()

    def index_doc(self, e: Event) -> None:
        with self.lock:
            if self.inflight >= self.capacity:
                self.dropped += 1
                return
            self.inflight += 1

        time.sleep(self.io_cost_s)  # translog cost
        time.sleep(self.io_cost_s)  # sync replication cost

        self.index.upsert(e.doc_id, e.version, e.payload)
        end = time.perf_counter()

        with self.lock:
            self.latencies.append(end - e.produced_ts)
            self.inflight -= 1


def pct(values: List[float], p: int) -> float:
    if not values:
        return float("nan")
    s = sorted(values)
    idx = int((p / 100) * (len(s) - 1))
    return s[idx]


def benchmark(
    n_events: int = 30000,
    doc_space: int = 3000,
    partitions: int = 8,
    writers: int = 4,
    clients: int = 80,
) -> None:
    random.seed(3)
    base_versions = [0] * doc_space
    events: List[Tuple[int, int, str]] = []
    for _ in range(n_events):
        doc = random.randrange(doc_space)
        if random.random() < 0.1 and base_versions[doc] > 0:
            v = base_versions[doc] - 1  # inject out-of-order versions
        else:
            base_versions[doc] += 1
            v = base_versions[doc]
        events.append((doc, v, f"v{v}"))

    # Push baseline
    push = PushIndexerBaseline(capacity=20, io_cost_s=0.003)
    chunks = [events[i::clients] for i in range(clients)]
    threads = [
        threading.Thread(
            target=lambda ch: [
                push.index_doc(Event(d, v, p, time.perf_counter()))
                for d, v, p in ch
            ],
            args=(ch,),
        )
        for ch in chunks
    ]
    t0 = time.perf_counter()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    push_time = time.perf_counter() - t0
    time.sleep(0.2)

    # Pull-based
    log = PartitionLog(partitions)
    engine = PullIngestionEngine(log, partitions=partitions, writer_partitions=writers)
    engine.start()

    chunks = [events[i::clients] for i in range(clients)]
    threads = [
        threading.Thread(
            target=lambda ch: [
                log.append(Event(d, v, p, time.perf_counter())) for d, v, p in ch
            ],
            args=(ch,),
        )
        for ch in chunks
    ]
    t1 = time.perf_counter()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    produce_time = time.perf_counter() - t1

    # wait for catch-up and processing drain
    deadline = time.perf_counter() + 8.0
    while time.perf_counter() < deadline:
        with engine._lock:
            processed = engine.processed
        if engine.lag() == 0 and processed >= n_events:
            break
        time.sleep(0.05)
    engine.stop()

    print("\n=== Benchmark (illustrative; tune params to amplify spike effects) ===")
    print(f"{'Mode':<12} {'Dropped':>8} {'Docs':>8} {'P50(ms)':>10} {'P99(ms)':>10} {'Time(s)':>10}")
    print(
        f"{'PUSH':<12} {push.dropped:>8} {push.index.size():>8} "
        f"{pct(push.latencies,50)*1000:>10.2f} {pct(push.latencies,99)*1000:>10.2f} {push_time:>10.2f}"
    )
    print(
        f"{'PULL':<12} {0:>8} {engine.index.size():>8} "
        f"{pct(engine.latencies,50)*1000:>10.2f} {pct(engine.latencies,99)*1000:>10.2f} {produce_time:>10.2f}"
    )
    print(
        f"\nPULL processed={engine.processed}, applied={engine.applied}, "
        f"remaining_lag={engine.lag()}, batchStartPointer~{engine.batchStartPointer}"
    )


if __name__ == "__main__":
    benchmark()
