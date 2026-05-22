# RankFlow Playground Prototype

One-screen summary (10 lines max)
- Problem: commerce search must stay millisecond-fast at massive scale while optimizing for conversion intent.
- Change: Shopify used RankFlow (DSL) + TurboDSL (runtime) so data scientists ship Python-like ranking changes that execute at C++ speed.
- Result: TurboDSL Phase 2 delivered a 48% speedup in ranking feature computation with the exact same DSL syntax.
- Core lesson: same DSL, different engines (baseline interpreter → optimized runtime) with perf gates on every PR.

Prototype map
- `rankflow_playground.cpp` — single-file C++ playground: baseline interpreter vs. turbo bytecode engine, shared DSL, microbench + ±2% tolerance gate.

Quick start
- Build: `g++ -O3 -std=c++20 rankflow_playground.cpp -o rankflow_bench`
- Run: `./rankflow_bench 200000 5 3` (args: docs, iterations per trial, trials). Defaults: 200000 docs, 5 iterations, 3 trials.
- Optional: override the DSL via `RANKFLOW_EXPR="0.5*relevance+0.3*popularity+0.2*brand_trust" ./rankflow_bench`

What the code shows
- Baseline path uses string-key lookups per doc (flexible, slower).
- Turbo path compiles the same DSL to bytecode with resolved variable indices (compatibility preserved, faster).
- Benchmark prints parse/compile/eval breakdown, docs/sec, speedup, and a ±2% perf gate verdict to mimic per-PR checks.

Flashcard-friendly anchors
- Baseline: `eval_baseline()` with `unordered_map<string,double>`.
- Turbo: `compile_turbo()` + `eval_turbo()` (bytecode + index-based access).
- Perf visibility: timings printed per trial + mean.
- Tolerance gate: `within_tolerance()` used in main’s “Perf check (±2% tolerance)” line.
