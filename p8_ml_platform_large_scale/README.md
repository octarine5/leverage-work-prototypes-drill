# Michelangelo-Style Toy Platform

This toy models the core concepts in Uber's Michelangelo post: feature store fetch at serving time, shared feature DSL for training/serving consistency, model repository, multi-model serving container with UUID/tag routing, and a benchmark that contrasts per-request feature computation vs precomputed Feature Store fetches.

## What it demonstrates
- **Training/serving consistency**: the same DSL expression list is compiled once and applied in both contexts.
- **Feature Store fetch path**: serving reads `avg_prep_1h` from a simulated Cassandra KV instead of recomputing it per request.
- **Pipelines**: batch precompute (7d) + streaming update (1h) write into the store; a baseline path scans raw events each request to show the latency penalty.
- **Serving container**: can host multiple models; deploy by UUID and optional tag for safe rollouts/A-B.
- **Benchmarking**: prints latency percentiles and throughput for baseline vs Feature Store fetch.

## Quick start
```bash
python michelangelo_toy.py --iters 20000 --hot-skew
```

Expected output (numbers vary by machine) follows CSV header:
```
Variant,n,p50_us,p95_us,p99_us,avg_us,throughput_rps
BaselineDirectScan,20000,~,~,~,~,~
ImprovedStoreFetch,20000,~,~,~,~,~
```
`ImprovedStoreFetch` should show lower latency and higher throughput because it avoids per-request scans by fetching from the store.

## File guide
- `michelangelo_toy.py`: all runtime code—FeatureStore, DSL compiler, model repo, serving container, pipelines, synthetic data builder, and benchmark harness.

## Extending the toy
- Add more DSL expressions and reuse them in both training/serving calls.
- Introduce a second model deployment and shift the `tag` mapping to mimic cutovers.
- Adjust `--hot-skew` and entity counts to see how hot keys stress the baseline path.
