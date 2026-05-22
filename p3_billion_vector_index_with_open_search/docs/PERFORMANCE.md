# PERFORMANCE — p3-billion-vector-index

Two layers of evidence:

1. **Real** measurements from a 30-second Locust run against `app.py` (the NumPy proxy — 50k × 64-d vectors, single-process uvicorn on `127.0.0.1:8402`).
2. **Projected** (📐) numbers for the OpenSearch + FAISS billion-scale target, derived from `uber_opensearch_vector_tuning_sim.py` and the Uber tuning post anchors. These are **not** measured locally; the prototype is too small to surface the relevant cliffs.

## 1. Methodology

- **Load tool**: Locust 30 s, 20 concurrent users, ramp 5 users/s.
- **Workload mix**: 20× `/search` (random 64-d query, K=10) : 1× `/status`.
- **Service**: `python3 -m uvicorn app:app --host 127.0.0.1 --port 8402` (single worker, default loop).
- **Host**: Darwin 25.2, MacBook Pro, Python 3.14. No CPU affinity, no warm-up control.
- **Caveat**: 50k×64 brute-force dot-product runs in ~1–2 ms — the proxy hits the network/event-loop floor, not the index. Treat as a "wiring is fast enough" check, not a representative billion-vector measurement.

## 2. Real results — NumPy proxy

| Endpoint | Reqs | p50 | p90 | p95 | p99 | p99.9 | Max | RPS |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| POST `/search` | 3995 | 4 ms | 7 ms | 9 ms | **13 ms** | 20 ms | 28 ms | 137.5 |
| GET `/status` | 205 | 2 ms | 4 ms | 6 ms | 8 ms | 10 ms | 10 ms | 7.1 |
| Aggregated | 4200 | 4 ms | 7 ms | 9 ms | **13 ms** | 20 ms | 28 ms | 144.6 |

- 0 failures across 4200 requests.
- p99 13 ms — comfortably below the 120 ms billion-scale target, as expected for a 50k×64 brute-force inner product on a 4 GB+ M-class CPU.
- Throughput capped by the 20-user, 50–200 ms `wait_time` (20 / 0.125 ≈ 160 RPS theoretical ceiling). The service was nowhere near CPU-saturated.

## 3. Projected (📐) — OpenSearch + FAISS at 1.5B docs

Anchors lifted from `uber_opensearch_vector_tuning_sim.py::baseline_and_tuned_cases` and the Uber blog outcomes.

| Mode | Ingest wall-clock 📐 | I/O amp 📐 | Index size 📐 | p99 📐 | Sat. QPS 📐 |
|---|---:|---:|---:|---:|---:|
| **BASE** (default OS) | ~12 h | ~5.9× | 11 TB | 250 ms | 10 k |
| **TUNED** (knobs in `tuned_idx`) | ~2.5 h | ~1.5× | 4 TB | **<120 ms** | 10 k |
| TUNED + CSS | ~2.5 h | ~1.5× | 4 TB | <120 ms | 7 k (CSS CPU tax) |
| TUNED but heap miss | ~2.5 h | ~1.5× | 4 TB | **~20 000 ms** | 500 (disk-bound cliff) |

### Key knobs that buy the gains 📐

| Knob | Default | Tuned | Lever pulled |
|---|---|---|---|
| `refresh_interval` | 1 s | -1 (manual) | removes constant small-segment churn |
| `flush_threshold_mb` | 518 | 1024 | fewer, larger flushes |
| `seg_init_mb` | 1 | 10 | bigger initial segments → fewer merges |
| `segments_per_tier` / `max_merge_at_once` | 10 / 10 | 15 / 15 | more headroom before merge storm |
| `_source` + doc_values | on | **off** | 11 TB → 4 TB |
| `index_thread_qty` | 1 | 8 | per-node ingest parallelism |
| Spark partitions | 200 | 400 | client-side parallelism |
| Shards × replicas | 50 × 0 | 100 × 2 | smooth slowest-node tail (`replica_gain` in sim) |

## 4. SLO mapping

| SLO (from `DESIGN.md` §1) | Target | Real (proxy) | Projected (1.5B, tuned) |
|---|---|---|---|
| query p50 | <40 ms | 4 ms | ~40 ms 📐 |
| query p99 | <120 ms | 13 ms | <120 ms 📐 |
| sustained QPS | ≥10k | ~145 (cap = 160) | ~10k 📐 |
| ingest wall-clock | <3 h | n/a | 2.5 h 📐 |
| availability | 99.9% | 100% over 4200 req | — |

## 5. What's not measured (gaps & next steps)

- **Memory-fit cliff**: the 20-second p99 in `NO-MEM-FIT` is the single most dangerous failure mode and is not exercisable on the proxy. Need a staging cluster with controllable heap to validate.
- **Recall**: NumPy brute-force is exact; the production FAISS HNSW is approximate. Pre-swap recall gate (target ≥0.95) must run on real data.
- **Tail under merge storm**: synthetic; needs a real Lucene segment count.
- **CSS effect**: simulated as a flat 30% throughput tax (10k → 7k sat QPS); revisit if our shard count differs materially from Uber's.
- **Cold start**: uvicorn boot ~2.5 s; FAISS HNSW load for a 1B index is minutes — capacity plan must keep warm replicas.

## 6. Reproduce

```bash
cd /Users/diwang/Code/leverage_work_prototypes_drill/p3_billion_vector_index_with_open_search
python3 -m uvicorn app:app --host 127.0.0.1 --port 8402 &
sleep 3 && curl -fsS http://127.0.0.1:8402/health
python3 -m locust -f /tmp/p3_locustfile.py --headless -u 20 -r 5 -t 30s \
    --host http://127.0.0.1:8402 --csv /tmp/p3_perf
```

CSV artifacts: `/tmp/p3_perf_stats.csv`, `/tmp/p3_perf_stats_history.csv`.
