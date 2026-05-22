# Netflix-Style Ads Event Processing Pipeline — Design Doc

Status: design prototype; productionization scaffolding deferred.
Companion to `PROPOSAL.md`. Covers the four engineering anchors:
**(1) Service KPIs** · **(2) Interface** · **(3) Modules** · **(4) Key design decisions**.

## 1. Service KPIs (SLOs / SLIs)

| Tier | Metric | Target | Measurement | Error budget | Alert at |
|---|---|---|---|---|---|
| Latency | publisher decrypt/enrich p99 | < 50 ms | `publish_seconds{quantile="0.99"}` | 0.1% | > 100 ms |
| Lag | event ingestion p99 | < 2 s | source-to-sink lag | 0.1% | > 5 s |
| Throughput | sustained events | ≥ 250k /s | `rate(events_publish_total[1m])` | — | < 80% |
| Token size | client-cached bytes p95 | < 1 KB | client telemetry | — | > 2 KB |
| Quality | enrichment success rate | ≥ 99.99% | enriched / consumed | 0.01% | < 99.95% |
| Availability | publisher uptime | ≥ 99.95% | `1 - 5xx/total` | 22 min/mo | < 99.9% |
| Cost | $ / 1B events | < $30 | (publisher$ + registry$ + kafka$) / events | — | > $50 |

**SLO derivation.** 2 s ingestion lag is the threshold for near-real-time frequency capping. Token size <1 KB is a UX / device-storage limit on mobile clients. Throughput target derived from 30% YoY ad traffic forecast.

## 2. Interface

### 2.1 REST API (sketch from `prototype.py`)

| Method | Path | Purpose | Request | Response | Errors |
|---|---|---|---|---|---|
| GET | `/health` | Liveness | — | `{"status":"ok"}` | 503 |
| POST | `/v1/events` | Ingest raw event (from ads server) | `{token_ref, surface, ts}` | `{event_id, accepted: true}` | 4xx |
| GET | `/v1/registry/{token_ref}` | Resolve reference token to metadata | — | `{trackers[], decrypt_meta, ...}` | 404 |
| POST | `/v1/registry` | Register new tracker bundle | `{tracker_set}` | `{token_ref}` | 4xx |
| GET | `/metrics` | Prometheus | — | text/plain | — |

### 2.2 Event interface

| Topic / Stream | Direction | Schema | Partition key | Retention |
|---|---|---|---|---|
| `ads.events.raw` | in | `{token_ref, surface, ts, raw_payload}` | token_ref | 7 d |
| `ads.events.unified` | out (fan-out) | `{event_id, ad_id, user_id_hash, trackers, ts}` | ad_id | 30 d |
| `ads.registry.updates` | out | `{token_ref, tracker_set, ts}` | token_ref | compacted |

### 2.3 Backwards-compatibility policy

- Unified event schema additive only.
- Reference tokens immutable; new registry version = new token_ref.
- API additive within major version.

## 3. Module map

Sketched from `prototype.py`:

```
src/ads_events/
├── publisher.py        # central decrypt/enrich/hash
├── registry.py         # Ads Metadata Registry (KV) for tracker bundles
├── token.py            # reference-token shape + parse
├── fanout.py           # write to unified event topic
├── consumers/
│   ├── frequency_cap.py
│   ├── metrics.py
│   └── vendor_callback.py
└── benchmark.py        # baseline vs improved harness
```

| Module | Responsibility | Stable contract | Notes |
|---|---|---|---|
| `publisher.py` | One-time decrypt/enrich | event schema | Hot path |
| `registry.py` | Tracker-bundle KV | `get(token_ref)` | Cached |
| `token.py` | Reference token shape | wire format | Frozen |
| `fanout.py` | Topic write | partition strategy | Owns retention |
| `consumers/*` | Independent subscribers | unified event schema | Thin |

Dependency direction: ads producer → `publisher → registry + fanout`; consumers subscribe to `ads.events.unified`. No back-edges.

## 4. Key design decisions (ADR-lite)

### ADR-001 — Reference token + Ads Metadata Registry

- **Context.** Embedding all tracker bundles in the token bloated the client cache; mutating trackers required re-cutting tokens everywhere.
- **Options considered.**
  1. Keep large embedded tokens (baseline).
  2. Reference token + central registry (chosen).
  3. Per-tracker tokens (multiplies surface).
- **Decision.** Option 2 — token holds `token_ref`; consumers/publisher resolve via registry.
- **Trade-off accepted.** Registry becomes a tier-1 dependency; cache invalidation logic needed.
- **Reversal cost.** Medium — tokens in flight reference the registry.

### ADR-002 — Centralized publisher does decrypt/enrich once

- **Context.** Per-consumer parsing duplicated CPU and let consumer schemas drift.
- **Options considered.**
  1. Per-consumer decrypt/enrich (baseline).
  2. Central publisher; fan-out unified event.
  3. SDK-pushed enrichment (consumer-side library).
- **Decision.** Option 2 — publisher owns decrypt/enrich/hash; consumers consume unified events.
- **Trade-off accepted.** Publisher is a hot path with strict SLO.
- **Reversal cost.** High — fundamental to the design.

### ADR-003 — Kafka fan-out over direct consumer push

- **Context.** New vendors get added without producer changes; consumers self-serve subscription.
- **Options considered.**
  1. HTTP push from publisher to each consumer.
  2. Kafka topic per consumer.
  3. Single unified topic, consumer groups (chosen).
- **Decision.** Option 3 — single topic, consumer-group fan-out.
- **Trade-off accepted.** All consumers see all events; access control via topic ACL.
- **Reversal cost.** Low.

## 5. Failure modes & mitigations

| Failure | Detection | Mitigation | Owner |
|---|---|---|---|
| Registry unavailable | registry_lookup_failures | publisher caches last-good; reject new token_refs | service |
| Publisher backpressure | publish_lag spike | scale publishers; throttle producer | service |
| Schema drift in consumer | consume_error rate | versioned schema; quarantine | consumer team |
| Token_ref leak (PII) | audit log | scoped tokens, rotate | security |
| Topic partition skew | partition lag | re-partition / better key | platform |

## 6. Open questions

- TTL for registry entries — short for security, long for hit-ratio. Sweet spot?
- Encryption: at-rest in registry, in-transit on topic, end-to-end for vendor callback?

---
*Last updated: 2026-05-21. Owner: Ads Platform / Measurement.*
