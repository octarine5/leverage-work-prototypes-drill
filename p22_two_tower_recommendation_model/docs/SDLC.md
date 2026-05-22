# SDLC — p22 Two-Tower Recommendation Model

## 1. Branching

- `main` — protected, only fast-forward from `release/*` after CI green.
- `release/<yyyy-mm-dd>` — cut weekly; release-candidate hardening only.
- `feature/<id>-<slug>` — short-lived, branched off `main`.
- `model/<id>-<slug>` — model-only changes (architecture, hyperparams,
  training data slice). Required to attach an `eval_report.json` artifact.
- `hotfix/<id>-<slug>` — branched off the latest tag, merges back to both
  `main` and the active release.

Commit prefix: `feat:`, `fix:`, `model:`, `ops:`, `docs:`, `chore:`.
PRs require 1 reviewer (2 for `model/` and `release/`).

## 2. CI/CD

### 2.1 PR pipeline (every push)

1. **Lint & typecheck** — ruff, mypy on `serving/`, `gateway/`, `two_tower/`,
   `dlrm/`.
2. **Unit tests** — pytest (`eval/`, `serving/`, model forward shape tests).
3. **Smoke boot** — start the gateway against in-memory fakes, hit `/health`
   and `/recommend` with a fixed seed; assert 200.
4. **Load smoke** — `locust --headless -u 10 -r 2 -t 30s` against gateway;
   fail the build if p99 > 200 ms or error rate > 1% on the smoke profile.

### 2.2 Model pipeline (only on `model/*` PRs)

1. Train on the pinned snapshot (`data/snapshot=<sha>`).
2. Compute recall@10/50/100 and NDCG@10 vs. the **champion** model.
3. **Recall regression gate** — block merge if any of:
   - `recall@100` drops > 0.5% absolute,
   - `recall@10` drops > 1.0% absolute,
   - NDCG@10 drops > 1.5% relative.
4. Upload artifacts (state dict, ONNX export, eval JSON, Faiss index) to the
   model registry with the PR SHA.

### 2.3 Release pipeline (on tag)

1. Build images: `gateway`, `two_tower`, `dlrm`.
2. Deploy to **shadow** — receives mirrored traffic, no client response used.
3. Promote to **canary** (5%) — auto-rollback if p99 > 80 ms for 10 min or
   error rate > 0.1% for 5 min.
4. Fleet rollout — 25% → 50% → 100% with 15-min holds; same auto-rollback
   guards.

## 3. Release

- Cadence: weekly (gateway + DLRM), embedding refresh nightly.
- Versioning: SemVer for code (`v1.4.2`), date-tag for embeddings
  (`emb-2026-05-21`).
- A blue/green Faiss index lives behind `index_manager.py`; promote a new
  index by atomic pointer swap.

## 4. Runbook

### 4.1 Recall drop in production

Symptom: `rec_fallback_total{reason="dlrm_error"}` spike, or business KPI
(CTR) drops > 5% week-over-week, or scheduled offline eval shows
recall@100 below baseline.

Steps:
1. Check `/health` on all services and Prom for error spikes.
2. Compare the active model tag vs. registry — confirm what is deployed.
3. If a recent model deploy correlates: roll back via `kubectl set image`
   (or `docker compose up -d` with the previous tag).
4. If embeddings are stale (see 4.3): trigger refresh, do not roll back.
5. Post-mortem: open a ticket, attach eval JSON diff.

### 4.2 ANN index swap

Trigger: nightly embedding refresh produces a new `index.faiss`.

Steps:
1. Refresh job writes to `artifacts/index-<date>.faiss` and uploads.
2. `index_manager.py` on each `two_tower` pod downloads, builds in a side
   slot, runs a self-check (sample 100 queries, recall@100 vs. previous
   index ≥ 99%).
3. On pass: atomic pointer swap. On fail: keep old index, page on-call.
4. Manual rollback: `POST /admin/index/rollback` reverts the pointer.

### 4.3 Embedding lag

Symptom: `rec_index_size_items` stale or Kafka consumer lag on the embedding
refresh topic.

Steps:
1. Check the refresh job (`scripts/refresh_embeddings.py`) — last successful
   run timestamp.
2. If job failed: re-run on a fresh snapshot; do not let lag exceed 36h.
3. If Kafka consumer is stuck: restart the consumer pod; clear stale offsets
   only with explicit approval.
4. While lagged: new items have no embedding. Gateway returns warm-start
   fallback (popular-in-segment). Track impact on KPIs.
