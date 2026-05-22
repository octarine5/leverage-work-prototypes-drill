# PERFORMANCE — p1-pull-based-index

## Measured: in-memory FastAPI shim (`app.py`)

Real numbers from `locust -u 20 -r 5 -t 30s` against `uvicorn app:app` on
127.0.0.1:8201, single worker, macOS dev box (2026-05-21).

| Metric | Value | SLO | Status |
|---|---|---|---|
| Requests | 9,113 | — | — |
| Failures | 0 | < 0.05 % | PASS |
| Aggregated throughput | 306 RPS | — | — |
| Aggregated p50 | 4 ms | — | — |
| Aggregated p95 | 17 ms | — | — |
| Aggregated p99 | 33 ms | < 150 ms | PASS |
| Aggregated p99.9 | 110 ms | — | — |
| Max latency | 138 ms | — | — |

Per-endpoint (p99 / RPS):

| Endpoint | p99 (ms) | RPS |
|---|---|---|
| `POST /ingest` | 34 | 174.9 |
| `POST /ingest/batch` | 37 | 41.8 |
| `GET /index/{doc_id}` | 24 | 28.6 |
| `GET /status` | 26 | 57.9 |
| `GET /health` | 100 | 2.6 |

Locust SLO gate: **PASS** (p99 33 ms < 150 ms budget, 0 errors < 0.05 % budget).

CSV: `/tmp/p1_perf_stats.csv`. Locust log: `/tmp/p1_locust.log`.

### What the shim numbers do and do not tell us

- They tell us the HTTP framing, observability middleware, locust task mix,
  and the idempotent-versioning path are correct end-to-end.
- They do **not** characterize index-store fsync latency or replay
  throughput. Those live in the next section as projections (📐).

> The earlier "Kafka not running locally" caveat is gone — the
> `docker-compose.yml` now ships a bitnami/kafka:3.7 (KRaft) sidecar wired
> to the service via `KAFKA_BOOTSTRAP_SERVERS=kafka:9092`. Run
> `docker compose up -d --wait && make load` to get real wire-level
> consumer-lag, rebalance, and produce-latency numbers from the same locust
> harness — no host-side `scripts/kafka_start.sh` required.

## 📐 Projected: production with Kafka + persistent index

Assumptions: 6-broker Kafka cluster, replication factor 3, 64 partitions on the
docs topic, 8 indexer pods each running 4 writer threads, RocksDB-backed
index store on NVMe.

| Metric | Projection | Basis |
|---|---|---|
| Steady-state throughput | 📐 ~80k events/s cluster-wide | 64 partitions × ~1.3k events/s per partition; `pull_vs_push_ingestion_demo.py` benchmark extrapolated. |
| Per-pod ingest p99 | 📐 < 60 ms | Shim p99 (34 ms) + RocksDB write p99 budget (~20 ms) + buffer. |
| Freshness lag p99 (produce→visible) | 📐 < 2 s | Kafka linger 50 ms + consumer poll interval 100 ms + writer drain p99 60 ms + safety margin. |
| Replay throughput | 📐 3–4x steady-state | Replay disables produce-side rate-limit; writer pool is the bottleneck, and bulk-mode RocksDB writes are ~3x faster than steady-state mixed reads/writes. |
| Recovery from full rebuild | 📐 retention / 3 = ~8 h for 24 h retention | Replay throughput projection above. |
| Rebalance pause | 📐 < 5 s p99 | `max.poll.interval.ms = 30000`, healthy `poll()` < 100 ms. Pods that exceed the interval get kicked; runbook covers this. |

## Bottleneck analysis (in order of expected first-to-saturate)

1. **Writer pool concurrency** — the writer is the only path from consumed
   event to index commit. Tunable: `INGEST_WRITER_CONCURRENCY`. Saturation
   surfaces as `ingest_queue_depth` approaching `ingest_queue_max`.
2. **Index store write amplification** — RocksDB compaction stalls dominate
   tail latency under sustained write load. Mitigation: tiered compaction,
   pre-warmed bloom filters, separate WAL device.
3. **Kafka consumer poll discipline** — exceeding `max.poll.interval.ms`
   triggers a rebalance storm. Defense: bound per-poll work via
   `max.poll.records` and watch `index_update_duration_seconds` p99.
4. **GC / page-cache pressure** — JVM-side on the broker, Python GIL on the
   indexer for the prototype. A Rust/Go rewrite of the hot path is a known
   v2 follow-up (see ADR-002 placeholder in DESIGN.md).

## How to reproduce the shim numbers

```bash
cd /Users/diwang/Code/leverage_work_prototypes_drill/p1_pull_based_index
python3 -m uvicorn app:app --host 127.0.0.1 --port 8201 &
sleep 3
cd loadtest
python3 -m locust -f locustfile.py --headless -u 20 -r 5 -t 30s \
    --host http://127.0.0.1:8201 --csv /tmp/p1_perf
```

The locust file enforces the SLO gate via `events.test_stop` and exits non-zero
on burn, so CI can use it as-is for stage 5 of the pipeline.
