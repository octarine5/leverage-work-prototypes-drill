# Pinterest-Style GPU Inference Serving — SDLC

How a change ships, from local edit to production GPU fleet. Companion to
`PROPOSAL.md`, `DESIGN.md`, `PRODUCT.md`.

## 1. Environments

| Env | Purpose | GPU | Traffic | Owner |
|---|---|---|---|---|
| local | unit + sim benchmark | none (NumPy proxy in `app.py`) | synthetic via Locust | engineer |
| ci | lint + tests + sim sweep | none | none | platform |
| staging | shadow inference on prod features | 1x A100 | 1% mirrored | platform |
| canary | live traffic on 1 GPU | 1x A100 | 1% live | platform + SRE |
| prod | live fleet | N x A100 | 100% | SRE |

## 2. Change flow

```
local edit  ->  PR  ->  CI (lint+test+sim)  ->  merge
            ->  staging deploy (auto)  ->  shadow-eval gate
            ->  canary (1% live, 30 min soak)  ->  prod rollout (10%/30%/100%)
            ->  observe SLOs for 24 h  ->  done
```

Each arrow has a gate:

| Gate | What we check | Source of truth |
|---|---|---|
| CI | unit + `pinterest_gpu_inference_sim.py` sweep stable; lint clean | GitHub Actions |
| shadow-eval | p99 within 10% of prod; scores within tolerance vs prod model | staging dashboard |
| canary | 30 min, error rate < 0.1%, p99 not regressed | Prometheus alert rules |
| prod ramp | 10% -> 30% -> 100%, 1 h dwell each; no SLO burn | Prometheus + on-call |

## 3. Versioning

- **Model artifact.** `{model_id}@{version}`. Static-shape contract is part of
  the version. Breaking the shape contract requires a new version.
- **API.** Additive within major; `/v1/...` until we change the request envelope.
- **CUDA Graph capture.** Pinned to a (driver, CUDA, cudnn) tuple — captured
  graphs are invalidated on any tuple change (ADR-001 in `DESIGN.md`).

## 4. Testing strategy

| Layer | Tool | What it catches |
|---|---|---|
| unit | pytest | feature-pack correctness, padding logic, cache eviction |
| sim sweep | `pinterest_gpu_inference_sim.py` | regressions in CPU vs naive-GPU vs opt-GPU model |
| load | Locust against `app.py /score` | request-handling + observability wiring on CPU proxy |
| shadow | staging GPU vs prod CPU | model-output drift, latency at real shapes |
| canary | live 1% on 1 GPU | tail latency under real traffic mix |
| chaos | driver-upgrade dry-run | CUDA Graph re-capture survives upgrade |

The Locust file lives at `/tmp/p12_locustfile.py` during the boot+load step in
`README.md` — it hits `/score` with random 50-pin batches against the NumPy
proxy. CSV stats land at `/tmp/p12_perf_stats.csv`.

## 5. Observability contract

Provided by `monitoring/observability.py`:

- `/health` — liveness.
- `/ready` — readiness (extended per-service in `app.py`).
- `/metrics` — Prometheus scrape.
- OTLP tracing — auto-on if `OTEL_EXPORTER_OTLP_ENDPOINT` is set.

SLO metric names match `DESIGN.md §1`. Renaming a metric is a doc-update PR,
not a code-only PR.

## 6. On-call

- **Pager owner.** Model Serving / GPU Platform rotation.
- **Top runbooks.**
  1. `h2d_copy_seconds` > 3 ms p50 — check pinned-memory budget; inspect for
     dynamic-shape leak that disabled graph replay.
  2. `nvidia_gpu_utilization` < 50% sustained — confirm batcher window not
     starving the GPU; check feature-pack hot path.
  3. CUDA Graph capture failure on model load — confirm driver/lib tuple
     matches captured-graph pin; fall back to dynamic-shape path with a SEV-3.
  4. Queue saturation — scale GPUs; consider lowering batch window.

## 7. Risks tracked through SDLC

| Risk | Stage caught | Mitigation |
|---|---|---|
| Static-shape regression | CI (sim) + shadow | shape-pinning lint + padding test |
| Driver-upgrade graph break | chaos | pinned tuple + canary first |
| Cache thrash under new model | shadow + canary | warm cache on deploy |
| FinOps drift | quarterly | $/1M-inferences trend report |

---
*Last updated: 2026-05-21. Owner: Model Serving / GPU Platform.*
