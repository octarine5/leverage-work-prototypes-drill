# SDLC.md - p14-ads-retrieval-pinterest-gpu

## Branching

- `main` - always deployable. Protected; requires 1 review + green CI.
- `feature/<ticket>-<slug>` - dev branches. Squash-merge into `main`.
- `release/<yyyy.mm>` - cut from `main` for the monthly index epoch. Bugfixes
  cherry-picked back to `main`.
- `hotfix/<slug>` - cut from latest release tag for prod-only fixes.

## CI / CD

Pipeline runs on every PR and on every push to `main`.

1. **Lint + type-check** - ruff + pyright on `app.py`, `loadtest/`,
   `monitoring/`.
2. **Unit tests** - pytest. Must cover the prototype's recall + freshness
   helpers.
3. **Smoke** - boot uvicorn, hit `/health`, `/ready`, `/index/status`.
4. **Load gate** - locust headless run (20 users, 30s) against a Docker
   container. Fail if p99 > 50ms or error_rate > 0.01%.
5. **Recall@1000 regression gate** - run nightly eval against a frozen
   gold set. **PR fails if recall@1000 drops by more than 0.5 absolute points
   vs `main`.** This is the hard gate that protects against silent embedding /
   index regressions.
6. **Container build** - tag with `git sha`. Push to internal registry.
7. **Staging deploy** - kustomize apply to `ads-retrieval-staging`. Run a
   1-min shadow-traffic mirror from prod.
8. **Prod deploy** - manual approval. Canary 5% -> 25% -> 100% with auto-
   rollback on p99 or error-rate regression (Argo Rollouts).

## Release

- Cadence: weekly minor (`v2026.05.x`), monthly index epoch
  (`v2026.05.0` -> `v2026.06.0`).
- Index epochs require an offline recall report and a FinOps sign-off (GPU
  cost projection).
- Cut a Git tag, draft notes in `docs/CHANGELOG.md`, post to #ads-retrieval.

## Runbook (oncall)

### Alert: GPU OOM (`gpu_oom_total` > 0)
1. Confirm with `kubectl exec -it <pod> -- nvidia-smi`.
2. Drain that pod (`kubectl cordon` + `delete`); replicas refill.
3. If multiple pods: cut traffic to CPU fallback (`featureflag
   retrieval.force_cpu=true`) and roll back the last index push.
4. Root-cause: most often a batch with too-large `k`. Check
   `retrieval_served_path_total{path="gpu_ann"}` for a spike in `k>=5000`
   requests and clamp on the client.

### Alert: recall drop (`retrieval_recall_at_k{k="1000"}` < 0.90)
1. Pull the last 7 days of recall from Grafana - is it a slow drift or a
   step?
2. Step drop -> roll back the latest model_version (set `MODEL_VERSION` env
   to previous tag, rollout restart).
3. Drift -> file a ticket for the embedding team; doesn't page on its own
   unless < 0.85.
4. Verify by re-running the nightly eval job manually:
   `python tools/eval_recall.py --k 1000 --gold golden_v3.parquet`.

### Alert: embedding refresh stuck (`embedding_age_seconds` p99 > 7200)
1. Check the refresh CronJob: `kubectl logs -n batch
   cronjob/embedding-refresh --tail=200`.
2. Common causes:
   - Upstream feature store lag - check the `feature-store` dashboard.
   - S3 throttling on the embedding shard upload - retry the job.
   - GPU index builder OOM - rerun with `--shard-size 5e8`.
3. While refresh is stuck, serve stale embeddings (default behavior). Recall
   degrades slowly; no need to page if < 4h stale.

## Observability hooks

All metrics emitted by `monitoring/observability.py`. Dashboards live in
`monitoring/grafana/`. Tracing exports to OTLP if `OTEL_EXPORTER_OTLP_ENDPOINT`
is set in the pod env.
