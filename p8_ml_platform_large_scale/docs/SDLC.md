# SDLC — Michelangelo-Style ML Platform

How a change moves from "data scientist has an idea" to "1% of production
traffic" with the platform's guardrails.

## 1. Branch / dev
- Data scientist works in a notebook against the offline feature store (Hive
  snapshot). Reuses already-registered DSL expressions when possible; new
  expressions land via PR to the DSL registry.
- ML engineer iterates on the serving wrapper inside `app.py` (this repo) or
  the multi-tenant serving container (production).
- Local dev: `uvicorn app:app --reload` + `python michelangelo_toy.py` for the
  feature-store vs direct-scan benchmark.

## 2. CI
- **Lint + types:** ruff, mypy on `app.py`, `monitoring/`, `michelangelo_toy.py`.
- **Unit tests:** DSL compiler determinism, feature-store get/put round-trip,
  model registry tag move semantics.
- **Contract tests:** request/response schema for `/predict`, `/models`,
  `/features/{user_id}` (pinned via Pydantic models).
- **Train/serve parity probe:** sample 1k entities, run the same DSL through
  the offline and online paths, assert byte-equal vectors.
- **Performance smoke:** Locust run at 20 users / 30 s (this repo, Step 3).
  Fail if p95 > 50 ms or RPS < 200 on the in-memory shim.

## 3. Review
- Two-reviewer rule for `app.py`, `monitoring/`, and DSL registry changes
  (platform-shared blast radius).
- ML eng owns serving wrapper PRs; data scientist owns DSL PRs; MLOps signs
  off on registry / tag-routing changes.

## 4. Staging
- Deploy new model UUID with tag `canary`. Real traffic shadows production
  for 1 h: compare score distributions + feature-fetch latencies vs `stable`.
- Watch the parity dashboard (offline-online feature diff) and the per-UUID
  inference latency histogram.

## 5. Rollout
- Move `canary` → 1% → 10% → 50% → 100% by re-pointing the tag on the
  registry (`POST /v1/models/{uuid}/tag stable`). No binary redeploy.
- Each step requires the prior step to have cleared its SLO window with no
  budget burn (p99 < 30 ms, error rate < 0.1%).

## 6. Observability + rollback
- **Metrics:** `http_requests_total`, `http_request_duration_seconds` (from
  `monitoring/observability.py`), plus model-level `inference_seconds{uuid}`
  and `feature_fetch_seconds{store}`.
- **Tracing:** OTLP span per request when `OTEL_EXPORTER_OTLP_ENDPOINT` is
  set; spans annotate model_uuid + tag.
- **Rollback:** tag move is O(ms) — flip `stable` back to the prior UUID;
  no rebuild required. This is the platform's main reliability lever.

## 7. Decommission
- A model UUID with no tag pointer + no traffic for 30 d is archived (artifact
  retained, registry row marked inactive). DSL expressions stay — they may be
  reused by other models.
