# PRODUCT — Michelangelo-Style ML Platform

## Problem
Each product team trains and deploys models on bespoke infrastructure: ad-hoc
feature pipelines, divergent train/serve code paths, no shared serving fleet.
The result is duplicated work, train/serve skew bugs, poor GPU utilisation, and
weeks of integration cost for every new model.

## Vision
A single Michelangelo-style platform that owns the boring 80% — feature store,
model repo, multi-tenant serving container, monitoring — so teams ship models
in days, not quarters, and platform-wide reliability/cost wins compound.

## Personas

### 1. ML Engineer (primary user of serving + registry)
- Wants: deploy a new model UUID, canary 1% traffic, promote tag `stable` once
  metrics are clean. Hot-swap without redeploying the binary.
- Pain today: writes a custom Flask shim per model; copy-pastes feature code.
- Success: `POST /v1/models`, `POST /v1/models/{uuid}/tag stable` — done.

### 2. Data Scientist (primary user of features + training)
- Wants: explore features in a notebook, register reusable DSL expressions,
  back-test, and ship the same expressions to production with zero translation.
- Pain today: re-implements features in Python (train) and Java (serve);
  silent skew burns a quarter chasing a 1.5% AUC drop.
- Success: one DSL expression compiles to both code paths; offline-online
  parity diff alerts < 1/month.

### 3. MLOps / SRE (operates the platform)
- Wants: SLOs (p99 < 30 ms, GPU util ≥ 70%), capacity headroom dashboards,
  fast rollback, multi-tenant noisy-neighbor isolation.
- Pain today: per-team pages at 3 am with bespoke runbooks.
- Success: one paging tier, one runbook, error budgets visible per model UUID.

## Product surface (this prototype)
- `POST /predict` — inference path (model_id + user_id → score + features)
- `GET /models` — registry browse
- `GET /features/{user_id}` — admin feature lookup (debug train/serve skew)
- `GET /status`, `/health`, `/ready`, `/metrics` — operability

## Out of scope (prototype)
- Real Cassandra/Hive feature store, GPU serving, batch scoring at petabyte
  scale, model lineage UI. The toy preserves interface shapes so those drop in
  later without rewriting callers.

## Non-goals
- Replacing notebooks (Jupyter remains the modelling UI).
- AutoML — the platform serves whatever framework teams bring.

## Success metrics (platform-level)
- Time-to-first-prediction for a new model: < 1 week (today: ~1 quarter).
- Train/serve skew incidents/quarter: < 2.
- GPU fleet utilisation: ≥ 70% sustained.
- p99 inference latency: < 30 ms across hosted models.
