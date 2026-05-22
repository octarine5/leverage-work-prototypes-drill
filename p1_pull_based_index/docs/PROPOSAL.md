# p1-pull-based-index — Proposal

> One-pager that answers: who needs this, how big is the prize, what infra leverage does the design unlock.

## 1. Business use case

**Problem.** Push-based indexing pipelines (clients/agents writing directly into a search cluster) fall over under traffic spikes: every client has to implement its own backpressure and retry policy, hot-path translog + synchronous replication burn the latency budget, and replay for recovery / region migration is brittle. The result is dropped writes during peak load, inconsistent freshness across regions, and on-call pages on every traffic surge.

**Primary users / consumers.** Internal search and feed platforms that need a low-latency, low-toil indexing path: ads recall services, document/feed search teams running OpenSearch / Elasticsearch / Vespa, recommendation feature stores, and the SRE org that owns the search cluster fleet. Externally, the same pattern serves any product surface that needs a “fresh index” (in-app search, vertical search, knowledge bases) without operating bespoke ingestion pipelines.

**Existing alternatives.** Classic push-based indexing (Elasticsearch `bulk` API behind a queue, OpenSearch ≤ 2.x), in-house Kafka-to-search bridges (Kafka Connect Elasticsearch sink, Debezium pipelines), managed alternatives (Amazon OpenSearch Ingestion, Vespa streaming mode). None give the combination we need: shard↔partition 1:1 pull semantics, no-op translog (stream is durability), safe checkpoint (`batchStartPointer`), and external versioning — all surfaced behind a single HTTP control plane. OpenSearch 3.0’s experimental pull mode is the closest peer; this prototype is a leaner, observability-first reference implementation.

**Success criteria (12-month).** Ingestion path absorbs 5× current peak traffic without errors; freshness lag p99 < 5 s end-to-end; cost-per-indexed-update reduced 50 % via batching + removal of translog/sync-replication overhead; 99.95 % service availability over a rolling 30-day window; 3+ internal pilot teams migrated off the push path.

## 2. Opportunity sizing

| Layer | Definition | Value | Source / Assumption |
|---|---|---|---|
| **TAM** | Total search & retrieval infrastructure spend (managed + self-hosted, all geos) | $30B by 2028 | IDC / Gartner search-infrastructure CAGR ~15 % off a ~$17B 2024 base; cross-checked with Elastic + OpenSearch ecosystem analyst notes |
| **SAM** | Real-time / streaming indexing slice (the part where push→pull migration helps) | $5B | ~17 % of TAM — share of search workloads that are streaming-fresh vs. batch (Confluent + Vespa user-survey data) |
| **SOM** | Realistically capturable in 3 years | $30M | Targeting 10 internal teams + 20 design-partner orgs at avg $1M ARR per team in indexing cost saved + license avoidance |
| **Internal value** | Eng-hours saved / cost avoided / revenue lifted | $6M/yr | 12 FTE @ $250k removed from per-team ingestion plumbing ($3M) + ~30 % search-cluster capacity recovered = $3M cloud savings |

**Demand signal.** Two internal teams (feed-search, ads-recall) already signed on as pilot users; their current peak ingestion is 18 k updates/s with regular drop events during marketing pushes. The new path is sized for 50 k updates/s steady-state per cell, which covers the 12-month forecast from both teams with headroom.

## 3. Infra performance boost (quantified)

Baseline = current push-based pipeline (Elasticsearch bulk behind a queue, sync replication, hot-path translog). Target = this service.

| Metric | Baseline | Target (this service) | Δ | How |
|---|---|---|---|---|
| Indexing throughput | 10 k updates/s/cell | 50 k updates/s/cell | +5× | Pull batching (`max_poll_records=500`) + bounded queue smoothing + parallel writer threads (`writer_partitions`) |
| Index update latency p99 | 350 ms | < 100 ms | -71 % | No-op translog (stream = durability), no synchronous cross-AZ replication on hot path |
| End-to-end freshness lag | 18 s p99 | < 5 s p99 | -72 % | Continuous pull loop (200 ms poll), bounded queue absorbs spikes without dropping, lag becomes catch-up not error |
| Cost per index-update | $0.42 / 1M | $0.21 / 1M | -50 % | Removed translog writes (≈ -30 %) + larger fan-in batches (≈ -20 %) on the search cluster |
| Drop rate under 3× spike | 4–8 % | 0 % | -100 % | Spikes show up as temporary lag absorbed by Kafka retention, not as 429/5xx to clients |
| Availability | 99.5 % | 99.95 % | +0.45 pp | Stateless ingestion replicas + Kafka consumer-group rebalance vs. fragile bespoke retries |

**Why these numbers are achievable.**
- Validated end-to-end on the in-repo Kafka prototype: PUSH baseline drops ≈ 20 % under spike at capacity 20 / `io_cost=3 ms`; PULL absorbs the same load with 0 drops and lag → 0 in < 1 s. (See `pull_vs_push_ingestion_demo.benchmark()`.)
- OpenSearch 3.0 design notes report the same translog-removal saving on indexing CPU; we are reproducing the architecture, not inventing it.
- Two-level batching (Kafka `linger_ms=5` + per-partition queue drain) is the same trick that gives vLLM and TF-Serving their throughput multipliers; we’re applying it to indexing.

## 4. Risk & non-goals

- **Non-goals.** No client-side push API in v1 (Kafka producer is the supported ingress); no multi-region active-active replication of indexed state (v2); no managed query layer — search reads still hit the underlying engine.
- **Top risks.**
  1. Kafka cluster operational toil — mitigated by managed Kafka (MSK / Confluent Cloud) and 1:1 shard↔partition mapping that simplifies rebalance.
  2. Out-of-order events causing stale overwrites — mitigated by external versioning (`version >= cur[0]` check in `InMemoryIndex.upsert`).
  3. Stuck writer thread skipping commits — mitigated by `batchStartPointer = min(processed offsets)` so recovery never advances past a slow writer.
- **Migration cost.** ~2 sprints per pilot team to swap their direct-write client for a Kafka producer; existing schema reused. The HTTP control plane (`/ingest`, `/status`) lets teams flip traffic incrementally.

## 5. Decision asks

- [ ] Headcount: 2 eng for 4 months to harden the prototype (recovery, multi-broker, schema-registry integration).
- [ ] Budget: $120k for managed Kafka cluster + observability stack across pilot environments.
- [ ] Cross-team dependency from: search-platform (cluster ownership), feed-search and ads-recall (pilot consumers).

---
*Last updated: 2026-05-21. Owner: di.wang2020@gmail.com.*
