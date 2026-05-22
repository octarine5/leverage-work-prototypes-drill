# Uber-Style DistCp Replication Scaling — Proposal

> One-pager that answers: who needs this, how big is the prize, what infra leverage does the design unlock.

## 1. Business use case

**Problem.** Data replication (HiveSync + DistCp) hits a wall when daily replication jobs surge from 10k to 374k and volume jumps from 250 TB to 1 PB/day in a quarter. The P100 4-hour lag SLA and P99.9 20-minute SLO become unmeetable. Three structural problems dominate: a shared HDFS client causes JVM lock contention (Copy Listing is 90% of submission latency), sequential file concat takes 30 min on 500k-file directories, and 52% of jobs are trivial single-mapper transfers that still pay full container allocation cost.

**Primary users / consumers.** Analytics teams (Trino/Presto query freshness), ML training (training data freshness across DCs), bulk migration projects (e.g., 306 PB on-prem to cloud). Operators are the data platform replication team.

**Existing alternatives.** Stock DistCp + HiveSync (current; the problem), managed services (don't scale to PB/day in our cluster topology), per-team copy scripts (drift, no SLA), event-driven streaming replication (different latency tradeoff, doesn't fit batch use cases).

**Success criteria (12-month).** 5x replication capacity increase without proportional infra growth; P99.9 lag < 20 min; P100 lag < 4 h; 60% reduction in p99 Copy Listing latency; 97%+ reduction in mean Copy Committer latency; eliminate ~268k unnecessary container launches/day; successfully migrate 306 PB on-prem to cloud.

## 2. Opportunity sizing

| Layer | Definition | Value | Source / Assumption |
|---|---|---|---|
| **TAM** | Big-data replication + migration infra | $10B | IDC 2026 data integration / replication forecast |
| **SAM** | Petabyte-scale internal replication platforms | $2B | F500 + large tech orgs |
| **SOM** | 3-year capture (internal + design-partner) | $35M | Internal HDFS+S3 replication; 1 design partner |
| **Internal value** | Capacity + container savings + on-call | $22M/yr | 5x capacity at flat hardware ($15M) + 268k container launches × cost ($5M) + 2 FTE saved |

**Demand signal.** Replication backlog is the #1 data-platform incident category; 306 PB on-prem→cloud migration is committed and blocked without 5x throughput.

## 3. Infra performance boost (quantified)

Baseline = stock DistCp with shared HDFS client, sequential listing/committer, always-allocate containers.

| Metric | Baseline | Target (this service) | Δ | How |
|---|---|---|---|---|
| Copy Listing p99 latency | 0.77 s | 0.21 s | -72% | Per-job AM (no lock) + 6-thread parallel listing |
| Copy Committer mean latency | 0.19 s | 0.02 s | -88% | 10-thread parallel concat |
| Container setup mean | 0.009 s | 0.005 s | -50% | Uber Jobs skip alloc for 52% of jobs |
| Wall-clock for 200-job workload | 130 s | 72 s | -45% | Compound: 1.8x speedup |
| Container launches / day | ~520k | ~250k | -52% | ~268k Uber Job launches skipped |
| Replication capacity | 1.0x | 5.0x | +5x | Same hardware, same year |
| Replication lag SLA (P100) | breaching | < 4 h | + | Pipeline keeps up |
| Replication lag SLO (P99.9) | breaching | < 20 min | + | Pipeline keeps up |

**Why these numbers are achievable.**
- The Uber blog reports 60% p99 listing reduction and 97.29% mean committer reduction with 6 + 10 thread pools respectively; the prototype reproduces 72.9% and 88.6% (sim I/O floor is higher than real I/O).
- Lock-contention elimination (per-job AM owns its own HDFS client) is the biggest single move — it removes JVM-level serialization across components.
- Uber Jobs save container allocation for the 52% of trivially small jobs.

## 4. Risk & non-goals

- **Non-goals.** Not a replacement for streaming replication; no schema-aware copy (raw bytes); no cross-DC consistency model beyond DistCp semantics.
- **Top risks.** OOM from over-parallelization (need memory + core tuning); YARN queue saturation under burst (need circuit breaker); diminishing returns past 6/10 threads.
- **Migration cost.** ~2 weeks for HiveSync deployment + memory-tuning stress test; staged thread-count rollout per workload.

## 5. Decision asks

- [ ] Headcount: 4 eng for 9 months (HiveSync, DistCp internals, YARN ops, SRE).
- [ ] Budget: $300k for stress-test infra + observability uplift.
- [ ] Cross-team dependency from: YARN/HDFS owners, analytics consumers, cloud migration project.

---
*Last updated: 2026-05-21. Owner: Data Platform / Replication.*
