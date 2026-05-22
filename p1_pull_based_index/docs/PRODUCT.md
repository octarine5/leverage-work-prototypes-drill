# PRODUCT — p1-pull-based-index

## One-liner
A pull-based ingestion engine that consumes Kafka topics on the indexer's own
schedule and applies idempotent, externally-versioned upserts into a searchable
index — replacing the prior push-based RPC fan-out that coupled producer
throughput to indexer capacity.

## Personas

### Search Infra Engineer (primary)
- **Owns**: index correctness, query freshness SLO, schema evolution.
- **Pain today**: push-based producers overrun the writer when one shard is hot;
  back-pressure manifests as 5xx at the producer, not as queue depth here.
- **Wins with p1**: indexer pulls at its own rate; hot shards self-throttle by
  consumer lag, never by 5xx storm.

### Ingest Pipeline Owner
- **Owns**: producer SDKs, schema registry, dead-letter routing.
- **Pain today**: every downstream indexer outage requires per-producer retry
  tuning and circuit breakers.
- **Wins with p1**: producers write once to Kafka and are done; replay and DLQ
  are centralized at the topic, not per consumer.

### SRE / On-call
- **Owns**: rollout, pager, runbook execution.
- **Pain today**: no clean pause/resume; mitigation requires producer-side
  rate-limit changes coordinated across teams.
- **Wins with p1**: `/control/pause` halts the writer without dropping events;
  Kafka holds the buffer. Resume drains lag visibly via `consumer_lag_records`.

## Features (in scope for the prototype)

1. **Pull-based ingest** — consumer-managed offset, no producer-side
   coordination required for back-pressure.
2. **Batched upserts** — `/ingest/batch` accepts up to N events per request to
   amortize index-write overhead; matches the shape the real engine commits to
   the index per Kafka poll.
3. **Idempotent external versioning** — every event carries a monotonic
   `version`; out-of-order or replayed events with `version <= current` are
   no-ops. Property-tested in CI.
4. **Pause / resume control plane** — `/control/pause` and `/control/resume`
   gate the writer; in-flight events finish, queued events stay queued.
5. **Observability surface** — Prometheus metrics + OTel traces installed by
   `monitoring/observability.py`; Grafana dashboard ships with the repo.

## Non-goals (ADR-derived)

- **No exactly-once across the broker boundary.** Idempotent versioning gives
  effectively-once at the index; we explicitly do not coordinate transactions
  with Kafka.
- **No multi-region active/active.** Single-region consumer group; DR is
  achieved by replaying from a retained topic, not by live mirroring.
- **No schema enforcement in the indexer.** Schema validity is the producer's
  contract via the schema registry; the indexer rejects only structurally
  malformed events.
- **No query path.** This service is the write side only; the read API lives
  in a downstream search service.
- **No tenant isolation in v1.** Single logical index; partition-per-tenant is
  a v2 design.

## Success metrics

| Metric | Target | Source |
|---|---|---|
| Indexed freshness p99 (produce→visible) | < 2 s | `freshness_lag_seconds` |
| `/ingest` HTTP p99 | < 100 ms (engine) / < 150 ms (shim) | locust CSV |
| Error rate on data path | < 0.05 % | `index_updates_failed_total` |
| Replay throughput vs steady-state | >= 3x | benchmark in `pull_vs_push_ingestion_demo.py` |
