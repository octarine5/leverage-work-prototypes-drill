# p1-pull-based-index — Design Doc

Companion to `PROPOSAL.md`. Covers the four engineering anchors:
**(1) Service KPIs** · **(2) Interface** · **(3) Modules** · **(4) Key design decisions**.

The system is a pull-based indexing service inspired by OpenSearch 3.0’s experimental pull mode:
shards pull from a Kafka topic with a static 1:1 shard↔partition mapping, push events into a bounded
per-partition queue, writer threads apply them to an in-memory index under external versioning,
and a safe checkpoint (`batchStartPointer = min(processed offset across writers)`) guards recovery.

## 1. Service KPIs (SLOs / SLIs)

| Tier | Metric | Target | Measurement | Error budget | Alert at |
|---|---|---|---|---|---|
| Latency | Index update p50 | < 30 ms | `index_update_duration_seconds{quantile="0.5"}` | — | p50 > 60 ms for 5 min |
| Latency | Index update p99 | < 100 ms | `index_update_duration_seconds{quantile="0.99"}` | 0.1 % of updates | p99 > 100 ms for 10 min |
| Freshness | End-to-end lag p99 (produced_ts → indexed_ts) | < 5 s | `freshness_lag_seconds{quantile="0.99"}` | — | > 10 s for 5 min |
| Throughput | Sustained indexing rate | ≥ 50 000 updates/s/cell | `rate(index_updates_total[1m])` | — | < 40 000/s for 10 min |
| Quality | Recall@10 vs ground truth (offline eval) | ≥ 0.95 | nightly batch eval job | — | < 0.93 in two consecutive runs |
| Availability | Ingestion success rate (no drops, no 5xx) | ≥ 99.95 % | `1 - rate(index_updates_failed_total[5m]) / rate(index_updates_total[5m])` | 21.6 min/month | < 99.9 % for 5 min |
| Cost | $ / 1M indexed updates | < $0.21 | (compute$ + Kafka$) / `index_updates_total` | — | > 1.5× target for 1 day |
| Saturation | Queue depth | < 60 % of `queue_max` | `ingest_queue_depth / ingest_queue_max` | — | > 80 % for 10 min |
| Saturation | Consumer lag | < 5 000 records/partition | `kafka_consumer_lag_records` | — | > 20 000 for 5 min |

**SLO derivation.**
- **p99 < 100 ms** comes from the search-product UX requirement that a write be visible to the next query in the same user session (typical 100–200 ms inter-request gap); we leave the rest of the budget for the read path.
- **Freshness < 5 s** matches the upstream business KPI for ads/feed recall: items created in the last 5 s should appear in retrieval. The prototype hits sub-second on a single broker; the 5 s budget covers cross-region replication.
- **Throughput ≥ 50 k/s** is 2.5× the current peak (18 k/s) plus head-room — same multiplier used in OpenSearch 3.0 sizing notes.
- **Recall@10 ≥ 0.95** is the existing ranker SLO; ingestion correctness must not degrade it. External versioning + safe checkpoint preserve this — confirmed by `engine.applied == engine.processed - out_of_order_events` invariant in the benchmark.
- **99.95 %** is the upstream search-platform SLA; we budget 0.04 pp of error for ingestion.

## 2. Interface

The prototype is a Python module plus a thin FastAPI shim that exposes the engine over HTTP for control/observation; the real data path is Kafka. Both interfaces are described below.

### 2.1 REST API (OpenAPI summary)

Served by a thin FastAPI app (`src/p1_pull_based_index/app.py`) that wraps `KafkaPullIngestionEngine`.

| Method | Path | Purpose | Request | Response | Errors |
|---|---|---|---|---|---|
| GET  | `/health`  | Liveness | — | `{"status":"ok","service":"p1-pull-based-index"}` | 503 |
| GET  | `/ready`   | Readiness — checks Kafka broker reachable + engine started | — | `{"ready":true,"deps":{"kafka":"up","engine":"running"}}` | 503 |
| GET  | `/metrics` | Prometheus exposition | — | text/plain | — |
| POST | `/ingest`  | Produce one event to the Kafka topic (control-plane shim; production ingress is direct Kafka) | `{"doc_id":int,"version":int,"payload":str}` | `{"partition":int,"offset":int}` | 400 schema, 503 broker down |
| POST | `/ingest/batch` | Produce a batch | `{"events":[Event,...]}` | `{"accepted":int}` | 400, 503 |
| GET  | `/status`  | Engine snapshot — counters + lag + checkpoint | — | `{"processed":int,"applied":int,"lag":int,"batchStartPointer":int,"partitions":int}` | — |
| GET  | `/index/{doc_id}` | Read indexed value (for debugging / freshness probes) | path: doc_id | `{"doc_id":int,"version":int,"payload":str}` | 404 |
| POST | `/control/pause`  | Pause consumer loop (control plane) | — | `{"paused":true}` | 409 if already paused |
| POST | `/control/resume` | Resume consumer loop | — | `{"paused":false}` | 409 |

Full schema: served by FastAPI at `GET /openapi.json` and `GET /docs` (Swagger UI).

### 2.2 Event interface (the production hot path)

| Topic / Stream | Direction | Schema | Partition key | Retention |
|---|---|---|---|---|
| `pull_ingest_demo` (prod: `<tenant>.docs.v1`) | in (Kafka → service) | JSON: `{doc_id:int, version:int, payload:str, produced_ts:float}` | `doc_id` (decimal-encoded bytes) → `doc_id % num_partitions` | 24 h hot / 7 d cold; replication factor 3 in prod |
| `index_audit.v1` | out (service → Kafka) | `{doc_id, version, applied:bool, batchStartPointer, ts}` | `doc_id` | 7 d |

Partition count is sized to indexing parallelism: `num_partitions = num_shards` (the 1:1 invariant). Consumer group is `pull-demo-<gen>` so a fresh deploy can reset offsets cleanly; production uses a stable group with manual offset commit driven by `batchStartPointer`.

### 2.3 Backwards-compatibility policy

- Additive only within a major version (new optional fields OK on the JSON event; no field removals).
- Deprecation window: 1 release / 90 days.
- Breaking changes go via `/v2/` URL prefix and a `v2`-suffixed Kafka topic.

## 3. Module map

```
p1_pull_based_index/
├── pull_vs_push_ingestion_demo.py   # in-memory PartitionLog + PullIngestionEngine + PushIndexerBaseline
├── kafka_pull_ingestion_demo.py     # entry point: real-Kafka KafkaPullIngestionEngine + benchmark
├── scripts/
│   ├── kafka_start.sh               # KRaft single-broker bring-up
│   └── kafka_stop.sh
├── src/p1_pull_based_index/         # (added in this rollout) thin FastAPI wrapper
│   ├── app.py                       # FastAPI factory; install_observability(); engine lifecycle
│   ├── routes.py                    # /ingest, /status, /index/{doc_id}, /control/*
│   └── models.py                    # Pydantic Event / Status schemas
├── monitoring/observability.py      # Prometheus + OTel wiring (idempotent install)
├── monitoring/prometheus.yml        # scrape config
└── monitoring/grafana/dashboard.json
```

| Module | Responsibility | Stable contract | Notes |
|---|---|---|---|
| `kafka_pull_ingestion_demo.KafkaPullIngestionEngine` | The data-plane: `start()`, `stop()`, `lag()`, `_consumer_loop`, `_writer_loop`, `_maybe_commit` | constructor signature + public methods | Production entry-point class; everything else wraps it |
| `pull_vs_push_ingestion_demo.PullIngestionEngine` | In-memory reference implementation used by tests and benchmark | `start/stop/lag/batchStartPointer` | Keep behaviour identical to Kafka engine for property tests |
| `pull_vs_push_ingestion_demo.InMemoryIndex` / `kafka_pull_ingestion_demo.InMemoryIndex` | External-versioned upsert | `upsert(doc_id, version, payload) -> bool` | Returns False on stale version — load-bearing |
| `routes.py` | HTTP serialization, validation, control-plane | path → handler | Thin; no business logic |
| `observability.py` | Prometheus counters/histograms + OTel spans + `/health`/`/ready`/`/metrics` | metric names + labels | Imported by `app.py` |
| `models.py` | Wire schemas | Pydantic class shape | Versioned with API |

Dependency direction: `routes → engine → kafka-python`. No back-edges.

## 4. Key design decisions (ADR-lite)

### ADR-001 — Pull-based ingestion over push-based

- **Context.** Clients pushing directly to the search cluster hit drops under spikes, force every team to implement bespoke backpressure, and make replay/migration brittle. OpenSearch 3.0 ships an experimental pull mode that addresses all three.
- **Options considered.**
  1. Keep push, add a server-side queue in front of the cluster (still push semantics, just a buffer).
  2. Pull-based ingestion with Kafka as durable buffer; shards consume from partitions 1:1.
  3. Pull-based ingestion with a custom log instead of Kafka.
- **Decision.** Option 2.
- **Trade-off accepted.** We take on Kafka operational complexity and lose the ability for low-volume clients to fire-and-forget over HTTP without a producer library. We gain: bounded-queue backpressure (the queue absorbs spikes as lag, not drops), trivial replay (seek to offset), and a durable buffer that lets us drop the in-process translog (`min.insync.replicas=1` on the topic is enough because the stream itself is the WAL).
- **Reversal cost.** Medium. The HTTP control plane (`/ingest`) gives us a fallback path for emergency push; we could repoint clients there in minutes, but capacity would drop ~5× until we re-add a queue.

### ADR-002 — Static shard↔partition 1:1 mapping (vs. dynamic assignment)

- **Context.** A consumer needs to know which shard it owns to write into the right index segment. Dynamic Kafka consumer rebalancing can move partition ownership at any time, which makes “shard X is owned by writer Y” undefined during rebalance.
- **Options considered.**
  1. Standard Kafka consumer-group rebalance (range / sticky assignor).
  2. Static shard↔partition 1:1 mapping with cooperative-sticky assignor and `partition_id = doc_id % num_partitions`.
  3. External assignment service (ZooKeeper / etcd).
- **Decision.** Option 2 — partition count is fixed at topic creation = `num_shards`, and `partition = doc_id % num_partitions` is enforced both producer- and consumer-side.
- **Trade-off accepted.** Re-sharding requires a topic re-key (offline migration job). In exchange, we get deterministic write ownership and stable per-shard checkpoints. This is the same trade-off OpenSearch 3.0 makes.
- **Reversal cost.** High. Reversing means re-introducing rebalance handlers and per-event shard-routing — touches the writer loop. Forcing reversal would be a re-sharding requirement that exceeds the offline migration budget.

### ADR-003 — `batchStartPointer = min(processed offset across writers)` as the safe checkpoint

- **Context.** A naive “commit the latest consumed offset” strategy can skip un-processed records if a writer thread crashes between consume and apply. We need a recovery invariant: after restart, every record up to the committed offset is guaranteed indexed.
- **Options considered.**
  1. Commit per-partition consumed offset every poll (Kafka default).
  2. Commit `max(applied offset)` per partition.
  3. Commit `min(applied offset across all writer threads)` — the `batchStartPointer`.
- **Decision.** Option 3, implemented in `KafkaPullIngestionEngine._maybe_commit` and `PullIngestionEngine._commit_loop`.
- **Trade-off accepted.** A slow writer holds the global checkpoint back — recovery may re-process records that faster writers already applied. We rely on idempotency (external versioning at `InMemoryIndex.upsert`) to make that safe. We give up some commit latency; we gain a hard at-least-once-with-no-skip recovery guarantee.
- **Reversal cost.** Low. Swap the commit math in `_maybe_commit`; the rest of the system is unchanged.

### ADR-004 — External versioning on `upsert` (vs. last-write-wins)

- **Context.** Pull ingestion plus parallel writer threads plus producer retries means events can arrive out of order. Last-write-wins would let a stale `v=3` overwrite a fresh `v=5`.
- **Options considered.**
  1. Last-write-wins (simplest; relies on Kafka ordering only).
  2. External versioning: keep the latest `version` per `doc_id` and reject older.
  3. CRDT-style merge per field (most general; heavy).
- **Decision.** Option 2 — `InMemoryIndex.upsert` returns False if `version < current_version`.
- **Trade-off accepted.** Caller must mint monotonic versions (we use a producer-side counter). We give up the ability to mix arbitrary writers without coordination. We gain idempotent writes that compose with the `batchStartPointer` recovery story.
- **Reversal cost.** Low — drop the version check; but doing so re-opens the stale-overwrite hole, so practically irreversible while ADR-003 stands.

## 5. Failure modes & mitigations

| Failure | Detection | Mitigation | Owner |
|---|---|---|---|
| Kafka broker down | `/ready` flips to 503; `kafka_consumer_lag_records` alert | service stays up serving `/health`; consumer auto-reconnects on broker recovery; producer-side retries with backoff | service |
| Slow writer thread stalls `batchStartPointer` | `(consumer_offset - batchStartPointer)` grows | autoscale writers; per-writer latency dashboard panel; emergency `/control/pause` to drain | service |
| Out-of-order events | `engine.applied < engine.processed` ratio drifts | external versioning ensures correctness; alert is informational, not a page | service |
| Pod OOM (queue too large) | restart count alert; container memory > 85 % | `queue_max` env var; HPA on CPU + queue-depth custom metric | platform |
| Recall@10 regression after ingestion change | nightly eval job | shadow eval + git revert; ADR-004 prevents stale overwrites that historically caused this | ML |
| Kafka rebalance during deploy | partition revoke logs | cooperative-sticky assignor + 30 s `session.timeout.ms`; pre-stop hook drains queues | service |

## 6. Open questions

- Should multi-region active-active use Kafka MirrorMaker or per-region independent topics with a CRDT-style merge? Lean toward MirrorMaker + per-region offset tracking.
- Schema-registry adoption: protobuf vs. Avro vs. keep JSON. Decision blocked on cross-team alignment with the existing event-bus team.
- Re-sharding workflow (ADR-002 hot-path): batch dual-write tool or stop-the-world replay? Need a sizing experiment before committing.

---
*Last updated: 2026-05-21. Owner: di.wang2020@gmail.com.*
