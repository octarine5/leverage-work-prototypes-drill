# Starlark + Cadence-Style Durable Workflow Runner — Proposal

> One-pager that answers: who needs this, how big is the prize, what infra leverage does the design unlock.

## 1. Business use case

**Problem.** Internal workflow tooling is split between proprietary JSON/YAML DSLs (cheap to author, terrible to express loops/conditionals/composability) and full-fat Cadence/Temporal workflows (deterministic but expensive to onboard non-Go engineers). Operators want a sandboxed, expressive workflow language that's cheap to ship, hard to misuse, and replay-deterministic — without rewriting our entire orchestration substrate.

**Primary users / consumers.** Internal platform teams writing ops automation (deploy, capacity ops, cost ops), data-pipeline teams expressing cross-system flows, and tooling/devexp teams shipping no-code-ish flow builders. Operators are the workflow platform team.

**Existing alternatives.** Pure JSON/YAML DSL (limited expressiveness), Cadence/Temporal in native Go/Java (high author bar), Argo workflows (k8s coupling), Step Functions / Composer (vendor lock-in and replay-determinism gaps).

**Success criteria (12-month).** 80% of new internal workflows authored in Starlark; workflow start latency p99 < 200 ms; deterministic replay 100% pass rate on persisted history; tarball-bundled `.star` workflows deployable in <30 s.

## 2. Opportunity sizing

| Layer | Definition | Value | Source / Assumption |
|---|---|---|---|
| **TAM** | Workflow orchestration tooling | $7B | Gartner 2026 workflow / iPaaS forecast |
| **SAM** | Engineering-org-facing durable orchestration | $1.5B | Subset for internal platform usage at large orgs |
| **SOM** | 3-year capture | $25M | Internal workflow team budget + replacement of in-house DSL |
| **Internal value** | Author time saved + reliability uplift | $8M/yr | 6 FTE saved on workflow authoring + reduced ops incidents |

**Demand signal.** Deploy automation, cost-ops automation, and data-pipeline orchestration teams have committed to a pilot — combined ~400 workflows.

## 3. Infra performance boost (quantified)

Baseline = in-house JSON/YAML DSL with blocking timers and no replay determinism.

| Metric | Baseline | Target (this service) | Δ | How |
|---|---|---|---|---|
| Workflow start latency p99 | 1500 ms | <200 ms | -87% | Pre-compiled Starlark + worker pool |
| Replay determinism pass rate | ~70% | 100% | + | History recorder w/ cursor; deterministic builtins |
| Author lines per workflow | ~200 | ~30 | -85% | Real conditionals/loops vs hand-rolled DSL |
| Crash recovery (resume from history) | manual | automatic | + | Cadence-style replay |
| Workflow throughput | 50/s | 500/s | +10x | Tarball bundles + worker pool |
| Side-effect drift on retry | high | zero | + | `uuid()`/`http.do()` recorded in history |

**Why these numbers are achievable.**
- Starlark is a sandboxed, deterministic-by-default Python-subset; the interpreter handles loops/conditions natively.
- Cadence-style "record on first run, read on replay" is a known-good pattern; we only need to keep the side-effect surface small (`sleep`, `uuid`, `http.do`).
- Tarball bundles let us ship one immutable workflow artifact per version — replay-safe.

## 4. Risk & non-goals

- **Non-goals.** Not a Temporal replacement for high-fan-out workflows (no child workflows in v1); no streaming output; no cross-language SDK beyond Starlark.
- **Top risks.** Starlark sandbox CVEs; history store size growth at high cardinality; replay drift from non-deterministic third-party libs accidentally imported.
- **Migration cost.** ~1 week per author to learn Starlark; tooling team rebuilds CI/CD bundler.

## 5. Decision asks

- [ ] Headcount: 3 eng for 6 months (1 Go runtime, 1 platform, 1 devexp).
- [ ] Budget: $400k for worker fleet + history store.
- [ ] Cross-team dependency from: existing orchestration platform team, CI/CD.

---
*Last updated: 2026-05-21. Owner: Workflow Platform.*
