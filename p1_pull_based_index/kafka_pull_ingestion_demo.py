# kafka_pull_ingestion_demo.py
# Real Kafka-backed pull-ingestion demo (KRaft single broker).
# Requires: ./scripts/kafka_start.sh running, .venv with kafka-python installed.

from __future__ import annotations

import json
import queue
import random
import threading
import time
from dataclasses import dataclass
from typing import Dict, List

from kafka import KafkaConsumer, KafkaProducer, TopicPartition
from kafka.admin import KafkaAdminClient, NewTopic
from kafka.errors import NoBrokersAvailable, TopicAlreadyExistsError


BOOTSTRAP_SERVERS = "localhost:9092"
TOPIC = "pull_ingest_demo"


@dataclass
class Event:
    doc_id: int
    version: int
    payload: str
    produced_ts: float


class InMemoryIndex:
    def __init__(self):
        self.store: Dict[int, tuple[int, str]] = {}
        self.lock = threading.Lock()

    def upsert(self, doc_id: int, version: int, payload: str) -> bool:
        with self.lock:
            cur = self.store.get(doc_id)
            if cur is None or version >= cur[0]:
                self.store[doc_id] = (version, payload)
                return True
            return False

    def size(self) -> int:
        with self.lock:
            return len(self.store)


class KafkaPullIngestionEngine:
    """
    Kafka-backed pull ingestion:
      KafkaConsumer -> per-partition queues (bounded) -> writer threads (per partition) -> InMemoryIndex
    batchStartPointer modeled as min processed offset across partitions.
    """

    def __init__(
        self,
        bootstrap_servers: str,
        topic: str,
        partitions: int,
        queue_max: int = 1000,
        max_poll: int = 200,
    ):
        self.bootstrap_servers = bootstrap_servers
        self.topic = topic
        self.partitions = partitions
        self.queue_max = queue_max
        self.max_poll = max_poll

        self.queues: Dict[int, queue.Queue] = {}
        self.processed_offsets: Dict[int, int] = {}
        self.index = InMemoryIndex()
        self.stop_evt = threading.Event()
        self.latencies: List[float] = []
        self.processed = 0
        self.applied = 0
        self.batchStartPointer = -1
        self._lock = threading.Lock()

        self.consumer: KafkaConsumer | None = None
        self._threads: List[threading.Thread] = []

    def _ensure_topic(self) -> None:
        admin = KafkaAdminClient(bootstrap_servers=self.bootstrap_servers, client_id="pull-demo-admin")
        try:
            admin.create_topics(
                [
                    NewTopic(
                        name=self.topic,
                        num_partitions=self.partitions,
                        replication_factor=1,
                        topic_configs={"min.insync.replicas": "1"},
                    )
                ]
            )
        except TopicAlreadyExistsError:
            pass
        finally:
            admin.close()

    def start(self) -> None:
        self._ensure_topic()
        group = f"pull-demo-{int(time.time())}"
        self.consumer = KafkaConsumer(
            self.topic,
            bootstrap_servers=self.bootstrap_servers,
            enable_auto_commit=False,
            auto_offset_reset="earliest",
            group_id=group,
            max_poll_records=self.max_poll,
            value_deserializer=lambda b: json.loads(b.decode("utf-8")),
            key_deserializer=lambda b: int(b.decode("utf-8")) if b else None,
        )
        # Trigger assignment
        self.consumer.poll(timeout_ms=100)
        parts = sorted(self.consumer.partitions_for_topic(self.topic) or [])
        self.queues = {p: queue.Queue(maxsize=self.queue_max) for p in parts}
        self.processed_offsets = {p: -1 for p in parts}

        t = threading.Thread(target=self._consumer_loop, daemon=True)
        t.start()
        self._threads.append(t)

        for p in parts:
            w = threading.Thread(target=self._writer_loop, args=(p,), daemon=True)
            w.start()
            self._threads.append(w)

    def stop(self) -> None:
        self.stop_evt.set()
        for t in self._threads:
            t.join(timeout=0.5)
        if self.consumer:
            self.consumer.close()

    def lag(self) -> int:
        if not self.consumer:
            return 0
        assignments = [TopicPartition(self.topic, p) for p in self.processed_offsets]
        end_offsets = self.consumer.end_offsets(assignments)
        with self._lock:
            return sum(
                end_offsets[tp] - (self.processed_offsets.get(tp.partition, -1) + 1)
                for tp in assignments
            )

    def _consumer_loop(self) -> None:
        assert self.consumer is not None
        while not self.stop_evt.is_set():
            records = self.consumer.poll(timeout_ms=200, max_records=self.max_poll)
            for tp, recs in records.items():
                q = self.queues[tp.partition]
                for r in recs:
                    q.put(r)  # bounded queue applies backpressure
            self._maybe_commit()
        # Final commit on shutdown
        self._maybe_commit()

    def _writer_loop(self, partition: int) -> None:
        q = self.queues[partition]
        while not self.stop_evt.is_set():
            try:
                record = q.get(timeout=0.1)
            except queue.Empty:
                continue

            payload = record.value
            applied = self.index.upsert(payload["doc_id"], payload["version"], payload["payload"])
            now = time.perf_counter()

            with self._lock:
                self.processed += 1
                if applied:
                    self.applied += 1
                self.latencies.append(now - payload["produced_ts"])
                self.processed_offsets[partition] = max(self.processed_offsets[partition], record.offset)

            q.task_done()

    def _maybe_commit(self) -> None:
        assert self.consumer is not None
        with self._lock:
            commit_offsets = {
                TopicPartition(self.topic, p): off + 1
                for p, off in self.processed_offsets.items()
                if off >= 0
            }
            mins = [off for off in self.processed_offsets.values() if off >= 0]
            if mins:
                self.batchStartPointer = min(mins)
        if commit_offsets:
            self.consumer.commit(offsets=commit_offsets)


def pct(values: List[float], p: int) -> float:
    if not values:
        return float("nan")
    s = sorted(values)
    idx = int((p / 100) * (len(s) - 1))
    return s[idx]


def produce_events(
    producer: KafkaProducer,
    topic: str,
    events: List[Event],
) -> None:
    for e in events:
        producer.send(
            topic,
            key=str(e.doc_id).encode("utf-8"),
            value=json.dumps(
                {
                    "doc_id": e.doc_id,
                    "version": e.version,
                    "payload": e.payload,
                    "produced_ts": e.produced_ts,
                }
            ).encode("utf-8"),
        )
    producer.flush()


def benchmark(
    n_events: int = 20000,
    doc_space: int = 2000,
    partitions: int = 4,
    clients: int = 40,
) -> None:
    random.seed(7)
    base_versions = [0] * doc_space
    events: List[Event] = []
    for _ in range(n_events):
        doc = random.randrange(doc_space)
        if random.random() < 0.1 and base_versions[doc] > 0:
            v = base_versions[doc] - 1
        else:
            base_versions[doc] += 1
            v = base_versions[doc]
        events.append(Event(doc, v, f"v{v}", time.perf_counter()))

    try:
        producer = KafkaProducer(
            bootstrap_servers=BOOTSTRAP_SERVERS,
            acks="all",
            linger_ms=5,
            retries=3,
        )
    except NoBrokersAvailable:
        raise SystemExit("Kafka is not running at localhost:9092. Start it via ./scripts/kafka_start.sh")

    engine = KafkaPullIngestionEngine(
        bootstrap_servers=BOOTSTRAP_SERVERS,
        topic=TOPIC,
        partitions=partitions,
        queue_max=2000,
        max_poll=500,
    )
    engine.start()

    chunks = [events[i::clients] for i in range(clients)]
    threads = [threading.Thread(target=produce_events, args=(producer, TOPIC, ch)) for ch in chunks]
    t0 = time.perf_counter()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    produce_time = time.perf_counter() - t0
    producer.close()

    deadline = time.perf_counter() + 12.0
    while time.perf_counter() < deadline:
        if engine.lag() == 0 and engine.processed >= n_events:
            break
        time.sleep(0.05)
    engine.stop()

    print("\n=== Real Kafka Pull Ingestion Benchmark ===")
    print(f"{'Dropped':>8} {'Docs':>8} {'P50(ms)':>10} {'P99(ms)':>10} {'Produce(s)':>12}")
    print(
        f"{0:>8} {engine.index.size():>8} "
        f"{pct(engine.latencies,50)*1000:>10.2f} {pct(engine.latencies,99)*1000:>10.2f} "
        f"{produce_time:>12.2f}"
    )
    print(
        f"\nProcessed={engine.processed}, applied={engine.applied}, "
        f"remaining_lag={engine.lag()}, batchStartPointer~{engine.batchStartPointer}"
    )


if __name__ == "__main__":
    benchmark()
