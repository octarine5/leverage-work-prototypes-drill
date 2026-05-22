# SDLC.md - p17-video-llm-tiktok-batch

## Branching

- `main` - always deployable. Protected; requires 1 review + green CI +
  green Neuron compile.
- `feature/<ticket>-<slug>` - dev branches. Squash-merge into `main`.
- `release/<yyyy.mm>` - cut from `main` for the monthly model epoch.
  Bugfixes cherry-picked back to `main`.
- `hotfix/<slug>` - cut from latest release tag for prod-only fixes
  (compile-toolchain pins, replica-packer crashes).

## CI / CD

Pipeline runs on every PR and on every push to `main`.

1. **Lint + type-check** - ruff + pyright on `app.py`, `main.py`,
   `monitoring/`.
2. **Unit tests** - pytest. Must cover the simulator's latency model,
   autobench p99 filter, and the `/moderate/batch` contract.
3. **Smoke** - boot uvicorn, hit `/health`, `/ready`, `/status`, and a
   2-video `/moderate/batch`.
4. **Load gate** - locust headless run (10 users, 30s) against a Docker
   container. Fail if p99 > 400ms or error_rate > 0.01%.
5. **Neuron compile gate** (M1+) - cross-compile the candidate model
   artifact against pinned Neuron SDK. **PR fails if compile errors or
   if the new artifact loses > 0.5pp on the frozen quality gold set.**
6. **Autobench gate** (M1+) - run `main.py` autobench on a 1k-request
   synthetic workload. **PR fails if best-config p99 > 200ms or if cost
   proxy regresses > 5% vs `main`.**
7. **Container build** - tag with `git sha`. Push to internal registry.
8. **Staging deploy** - kustomize apply to `moderation-staging`. Run a
   5-min shadow-traffic mirror from prod (1% sample).
9. **Prod deploy** - manual approval. Canary 1% -> 10% -> 50% -> 100%
   with auto-rollback on p99, error-rate, or accuracy-drift regression
   (Argo Rollouts).

## Release

- Cadence: weekly minor (`v2026.05.x`), monthly model epoch
  (`v2026.05.0` -> `v2026.06.0`).
- Model epochs require an offline accuracy report + a FinOps sign-off
  (Inf2 cost projection) + a T&S sign-off (false-negative diff vs prior
  epoch).
- Cut a Git tag, draft notes in `docs/CHANGELOG.md`, post to
  `#moderation-platform`.

## Runbook (oncall)

### Alert: queue backlog (`queue_depth / drain_rate > 60 min`)
1. Confirm with the Grafana queue board; check whether ingest is up or
   throughput is down.
2. Throughput down -> page ML platform; check `inference_seconds` p99
   for a step regression vs last hour.
3. Ingest up -> scale Inf2 ASG (`kubectl scale -n moderation
   deploy/inf2-worker --replicas=+25%`). Capacity headroom typically
   covers 1.5x peak.
4. If still over budget: feature-flag `moderation.fallback=cheap_classifier`
   for the long-bucket (1024) traffic so the LLM keeps up on short-form.

### Alert: post-quant accuracy drift (`accuracy_drift > 0.5pp`)
1. Pull the latest weekly eval report from S3.
2. Drift > 1pp -> roll back the latest model_version (set `MODEL_VERSION`
   env to previous tag, rollout restart). This is non-negotiable.
3. Drift 0.5-1pp -> file a ticket for ML; doesn't page on its own unless
   T&S confirms a false-negative spike on a sensitive category.
4. Verify by re-running calibration: `python tools/calibrate.py
   --model <version> --gold golden_v7.parquet`.

### Alert: Neuron core util < 50% for > 1 day
1. Check `replicas_per_instance` - are we under-packed? Compare to the
   most recent `autobench` recommendation.
2. If under-packed, raise replicas via the deployment knob; cost drops
   ~linearly with the increase.
3. If saturated but underutilized at the core level, the bottleneck is
   likely host CPU pre/post-processing (URL fetch + frame decode).
   Profile with `neuron-top` + py-spy; usually a queue depth fix.

### Alert: replica OOMKilled (`oom_total > 0`)
1. Confirm via `kubectl get events -n moderation | grep OOMKilled`.
2. Drop `replicas_per_instance` by 1, redeploy.
3. Open a ticket for ML to either shrink the model (LoRA prune) or to
   re-run autobench with a tighter memory budget.

## Observability hooks

All metrics emitted by `monitoring/observability.py`:
- `moderation_batches_total{status}` - batch outcomes.
- `moderation_videos_total{label}` - per-label counter.
- `inference_seconds` - per-video latency histogram.
- `queue_depth` - pending videos gauge.
- HTTP layer: `http_requests_total`, `http_request_duration_seconds`.

Dashboards live in `monitoring/grafana/`. Tracing exports to OTLP if
`OTEL_EXPORTER_OTLP_ENDPOINT` is set in the pod env.
