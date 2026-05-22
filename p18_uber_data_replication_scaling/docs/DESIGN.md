# Uber-Style DistCp Replication Scaling — Design Doc

Status: design prototype; productionization scaffolding deferred.
Companion to `PROPOSAL.md`. Covers the four engineering anchors:
**(1) Service KPIs** · **(2) Interface** · **(3) Modules** · **(4) Key design decisions**.

## 1. Service KPIs (SLOs / SLIs)

| Tier | Metric | Target | Measurement | Error budget | Alert at |
|---|---|---|---|---|---|
| Lag | replication lag P100 | < 4 h | source-vs-dest watermark diff | 0 violations | > 4 h any dataset |
| Lag | replication lag P99.9 | < 20 min | per-dataset quantile | 0.1% datasets | > 30 min |
| Latency | Copy Listing p99 | < 0.25 s | `copy_listing_seconds{quantile="0.99"}` | — | > 0.5 s |
| Latency | Copy Committer mean | < 0.05 s | `copy_committer_seconds_mean` | — | > 0.1 s |
| Consistency | replication window | bounded < 4 h | dataset-level | 0 | breach |
| Throughput | jobs / day | ≥ 400k | counter | — | < 80% |
| Resource | container launches / day | < 300k | counter | — | > 400k |
| Availability | HiveSync uptime | ≥ 99.9% | `1 - 5xx/total` | 43 min/mo | < 99.5% |

**SLO derivation.** P100 4 h / P99.9 20 min are inherited from Uber's published SLA. Listing p99 anchored on the 60% reduction claim (≈0.30 s → 0.21 s prototype). Committer mean anchored on the 97% claim. Container launches budget reflects the 268k/day savings.

## 2. Interface

### 2.1 Replication API (sketch from `prototype.py`)

| Method | Path | Purpose | Request | Response | Errors |
|---|---|---|---|---|---|
| GET | `/health` | Liveness | — | `{"status":"ok"}` | 503 |
| POST | `/v1/replication/jobs` | Submit replication job | `{dataset, src, dst, partitions?}` | `{job_id, classified_as: small|large}` | 4xx |
| GET | `/v1/replication/jobs/{id}` | Job status + per-phase latency | — | `{state, listing_s, mapping_s, committing_s}` | 404 |
| POST | `/v1/replication/circuit-breaker` | Toggle queue circuit breaker | `{enabled}` | `{state}` | 4xx |
| GET | `/v1/replication/lag` | Per-dataset lag report | — | `[{dataset, p100, p999}]` | — |
| GET | `/metrics` | Prometheus | — | text/plain | — |

### 2.2 Event interface

| Topic / Stream | Direction | Schema | Partition key | Retention |
|---|---|---|---|---|
| `replication.requests` | in | `{dataset, partitions, ts}` | dataset | 7 d |
| `replication.completed` | out | `{job_id, dataset, lag_ms, ts}` | dataset | 30 d |

### 2.3 Backwards-compatibility policy

- Uber Job threshold (512 MB, 200 files, 1 mapper) is a config; changes are staged with shadow runs.
- Thread-pool sizing (listing=6, committer=10) is per-deployment config.
- API additive within major.

## 3. Module map

Sketched from `prototype.py`:

```
src/distcp_scale/
├── baseline_distcp.py    # sequential, shared lock, always-allocate containers
├── improved_distcp.py    # per-job AM + parallel listing + parallel committer + Uber Jobs
├── copy_listing.py       # producer-consumer w/ blocking queue (preserves order)
├── copy_committer.py     # parallel concat with ThreadPoolExecutor
├── uber_job.py           # small-job detection + container skip
├── workload_gen.py       # 52/48 small/large distribution
├── circuit_breaker.py    # YARN queue backpressure
└── benchmark.py          # baseline vs improved + thread-scaling sweep
```

| Module | Responsibility | Stable contract | Notes |
|---|---|---|---|
| `improved_distcp.py` | Top-level orchestrator | job pipeline | Replaces baseline |
| `copy_listing.py` | Parallel listing | producer-consumer queue | Preserves block order |
| `copy_committer.py` | Parallel concat | thread pool | Memory-tuned |
| `uber_job.py` | Small-job fast path | (size, files, mappers) thresholds | Constants from blog |
| `circuit_breaker.py` | Queue overload protection | pause/resume submissions | Standard primitive |
| `workload_gen.py` | Benchmark workload | distribution constants | Reproducible |

Dependency direction: `improved_distcp → copy_listing → copy_committer → uber_job → circuit_breaker`. No back-edges.

## 4. Key design decisions (ADR-lite)

### ADR-001 — Move Copy Listing to per-job Application Master

- **Context.** A shared HDFS client across HiveSync components caused JVM-level lock contention; Copy Listing was 90% of submission latency.
- **Options considered.**
  1. Keep shared client; throw more CPU at it.
  2. Per-job AM with its own HDFS client (chosen).
  3. Separate listing microservice.
- **Decision.** Option 2 — each AM owns its client; no shared lock.
- **Trade-off accepted.** Each job pays its own listing overhead; can't share cached NameNode state.
- **Reversal cost.** Medium — touches AM lifecycle.

### ADR-002 — Parallel Copy Listing with producer-consumer queue

- **Context.** Sequential NameNode `getFileBlockLocations` per file scales linearly; we need parallelism without breaking block order in the sequence file.
- **Options considered.**
  1. Sequential (baseline).
  2. Parallel listing + unordered write.
  3. Parallel listing (6 producers) + single ordered writer thread (blocking queue).
- **Decision.** Option 3 — preserves the block-ordering invariant.
- **Trade-off accepted.** Single-writer is a serialization point, but at queue-throughput rate it's not the bottleneck.
- **Reversal cost.** Low.

### ADR-003 — Parallel Copy Committer (10 threads)

- **Context.** Sequential concat on 500k-file dirs took up to 30 min; parallelizing it gives 97% mean latency reduction at the cost of memory pressure.
- **Options considered.**
  1. Sequential (baseline).
  2. Parallel with bounded thread pool (10 threads).
  3. Per-file process fork (too heavy).
- **Decision.** Option 2 — 10 threads; tuned with stress tests for OOM avoidance.
- **Trade-off accepted.** More heap; need careful AM memory sizing.
- **Reversal cost.** Low.

### ADR-004 — Uber Jobs: skip container allocation for trivial jobs (bonus)

- **Context.** 52% of jobs are <512 MB, <200 files, single-mapper but each pays full container allocation (~50-80 ms each). Eliminating that saves ~268k container launches/day.
- **Decision.** If job classifies as Uber Job (size + file + mapper thresholds), execute inline; otherwise full YARN allocation.
- **Trade-off accepted.** Only safe for trivially small jobs; misclassification could starve the AM.
- **Reversal cost.** Low — config-driven thresholds.

## 5. Failure modes & mitigations

| Failure | Detection | Mitigation | Owner |
|---|---|---|---|
| AM OOM from parallelization | OOMKilled metric | tune heap; lower thread count | platform |
| AM heartbeat timeout from long listing | RM kills AM | parallelized listing keeps AM responsive | service |
| YARN queue saturation | queue_full counter | circuit breaker pauses submission | service |
| NameNode rate-limit on parallel calls | API throttle errors | per-job cap; back off | service |
| Migration competing with incremental | incremental SLA breach | rate-limit migration window | service |

## 6. Open questions

- Optimal thread counts (6/10) — workload-specific or universal?
- Cloud-side counterpart: do we still need DistCp or move to S3 native replication for new datasets?

---
*Last updated: 2026-05-21. Owner: Data Platform / Replication.*
