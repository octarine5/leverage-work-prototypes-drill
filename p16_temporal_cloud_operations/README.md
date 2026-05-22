# Temporal Cloud Operations Prototype

Playground that compares baseline orchestration vs a Temporal-inspired durable runner for cloud-operation steps. It simulates Netflix's reported reliability lift (transient deployment failures dropping from ~4% to ~0.0001%) by showing how durable execution survives crashes and transient cloud errors.

## One-Screen Summary (≤10 lines)
- Problem: Transient cloud-operation failures during deployments (e.g., in Spinnaker) caused ~4% deployment failures.
- Change: Orchestrate deployments as durable workflows (Temporal-style), later run on Temporal Cloud.
- Result: Transient deployment failures drop orders of magnitude (reported 4% → 0.0001%).
- Lesson: Durable execution that checkpoints progress is the lever; avoid unnecessary child workflow fan-out.
- Prototype: Baseline runner loses progress on crash; durable runner resumes from persisted history.
- KPI to watch: % of deployments failing due to transient cloud operation failures.
- Benchmark: Synthetic workload injects transient failures + crashes to expose the durability gap.

## What This Prototype Teaches
- Durable orchestration keeps deployment progress across crashes and retries, cutting transient-failure-induced deploy failures.
- Baseline best-effort sequencing with retries alone is fragile; crashes erase progress and spike failure rate.
- Minimal history store (JSONL) + resume loop approximates Temporal's durability in a toy model.

## How to Run
```bash
python prototype.py
```

Adjust workload knobs via CLI edits to `benchmark()` defaults:
- `trials`: number of deployments to simulate
- `k_steps`: steps per deployment
- `transient_p`: per-step transient failure probability
- `crash_p`: per-step crash probability (baseline loses progress; durable resumes)
- `max_retries`: retry budget per step

## File Tour
- `prototype.py`: Baseline vs durable runners, history store, and benchmark harness.
- `.history/`: Created at runtime; per-deployment JSONL event logs for the durable runner.

## Interpret the Output
- Table prints failure rates for baseline vs durable.
- Expect durable to show dramatically lower failure rate when crashes are present.
- If you set `crash_p=0`, both converge—illustrating why durability matters only when instability exists.

## Extend It
- Swap the history store for a real DB or object store to mirror production durability.
- Add workload mixes (long/short ops, heterogeneous retry budgets).
- Add a trace printer that reconstructs deployments from the history log to mimic workflow introspection.
