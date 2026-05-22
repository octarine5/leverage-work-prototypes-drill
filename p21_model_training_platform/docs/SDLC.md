# p21 Model Training Platform — SDLC

How code, models, and dashboards move from a developer laptop to
production. Sibling docs: `PROPOSAL.md`, `DESIGN.md`, `PRODUCT.md`,
`PERFORMANCE.md`.

## 1. Branching model

Trunk-based with short-lived feature branches.

| Branch | Lifetime | Protection | Purpose |
|---|---|---|---|
| `main` | permanent | required PR review + green CI + signed commits | always deployable; `deploy/` always points at the image built from the current `main` SHA |
| `feat/<short-slug>` | <1 week | none | a single feature or refactor; squash-merged into `main` |
| `fix/<short-slug>` | <2 days | none | a hot bug fix; cherry-picked to `release/*` if open |
| `release/v0.X` | until next minor cuts | required PR review | stabilization for a release tag; only fixes land here, never new features |
| `experiment/<owner>/<slug>` | indefinite | none | research scratch — never merged, never deployed |

**Commit hygiene.**
- Conventional commits (`feat:`, `fix:`, `refactor:`, `docs:`, `test:`,
  `chore:`, `perf:`).
- One logical change per PR. PRs <400 LOC of diff in 95 % of cases —
  larger PRs need a tagged reviewer ack to land.
- Squash on merge; the squash subject is the PR title.

**Tagging.** `vMAJOR.MINOR.PATCH`. MAJOR bumps when the REST API breaks;
MINOR bumps for new endpoints / new pillars; PATCH for fixes.

## 2. CI

Triggered on every push and every PR.

| Stage | Tool | Gate | Wall time |
|---|---|---|---|
| **Lint** | `ruff check`, `ruff format --check` | hard fail | ~10 s |
| **Type check** | `mypy mlplatform/` | hard fail on new errors only (baseline pinned) | ~30 s |
| **Unit tests** | `pytest tests/unit -q` | 100 % must pass; coverage ≥ 80 % on changed files | ~60 s |
| **API contract tests** | `pytest tests/api -q` (uses `httpx.AsyncClient`) | 100 % must pass | ~45 s |
| **Smoke** | `scripts/smoke_test.sh` — data → train → distill → LoRA → export → predict → drift | end-to-end exit 0 in <120 s | ~90 s |
| **Model accuracy regression** | see §3 | hard fail | ~3 min |
| **Load test (Locust SLO gate)** | `loadtest/locustfile.py --headless -u 50 -r 5 -t 6m` against the ephemeral CI service | p99 <500 ms, error rate <0.1 % | ~6 min |
| **Container build** | `docker buildx build deploy/` | image published to internal registry on `main` only | ~3 min |
| **Image scan** | `trivy image --severity HIGH,CRITICAL` | hard fail on HIGH/CRITICAL | ~1 min |

CI runs all stages in parallel where possible; the model-accuracy and
load-test stages depend on the smoke stage publishing artifacts to a CI
artifact bucket.

## 3. Model accuracy regression gate

This is the SDLC step most often forgotten on ML platforms. We treat
model quality the same way we treat unit-test coverage: it has a
threshold, it's checked in CI, and it blocks merge.

**Mechanism.**
1. CI runs `platform arch train --model teacher --epochs 2 --seed 13`
   on a fixed split (`PYTHONHASHSEED=13`, `torch.manual_seed(13)`,
   `numpy.random.seed(13)`, `random.seed(13)`).
2. CI runs `platform arch train --model student --epochs 2 --seed 13`.
3. CI runs `platform distill --teacher-run-id <teacher> --epochs 2 --seed 13`.
4. Each step records `val_acc` at the final epoch.
5. CI compares against the **baseline manifest** at
   `tests/regression/baseline.json` (committed into the repo).
6. Fail if any metric drops by more than the per-metric tolerance.

**Baseline manifest (illustrative).**

```json
{
  "teacher_val_acc":    {"baseline": 0.985, "tolerance": 0.005},
  "student_val_acc":    {"baseline": 0.965, "tolerance": 0.010},
  "distilled_val_acc":  {"baseline": 0.978, "tolerance": 0.010},
  "lora_merged_val_acc":{"baseline": 0.975, "tolerance": 0.015},
  "onnx_top1_match":    {"baseline": 1.000, "tolerance": 0.002}
}
```

**Updating the baseline.** Only via a PR titled `regression: bump
baseline (<reason>)` with two reviewers — one platform owner, one model
owner. The PR description must include the wall-clock improvement or
the accuracy improvement that justifies the new baseline.

**ONNX numerical equivalence.** `onnx_top1_match` checks that
top-1 predictions on a 1000-image validation slice agree between the
PyTorch model and the exported ONNX model. Anything below 0.998 is
treated as a silent export bug.

## 4. CD

Deploy targets in escalating order: `dev` → `staging` → `prod`.

| Stage | Trigger | Strategy | Soak |
|---|---|---|---|
| `dev` | every `main` SHA | rolling, `maxSurge=1`, `maxUnavailable=0` | none |
| `staging` | nightly cron + manual promote | blue-green via two `Deployment`s + Service selector swap | 30 min auto-soak with synthetic traffic from `loadtest/traffic_simulator.py` |
| `prod` | manual promote of a green `staging` SHA | canary: 5 % → 25 % → 100 %, 10 min per step | rollback automatic if `error_rate > 1 %` or `p99 > 600 ms` for 5 min during any step |

**Image promotion.** The same image SHA is promoted across all three
environments. No environment ever builds its own image.

**Config promotion.** Per-environment values live in
`deploy/k8s/values/{dev,staging,prod}.yaml`; **secrets** live in the
cluster's external secrets store, not in the repo.

**Deployed-model promotion.** A `deployed_model_id` lifecycle is
managed in the DB:
1. New export lands as `staged`.
2. Promote-to-canary changes status to `canary` and routes 5 % of
   `/predict` traffic to it (router pulls weight per `deployed_model_id`).
3. Promote-to-primary changes status to `primary`; the prior primary
   moves to `shadow` for 24 h then to `retired`.
4. PSI drift > 0.2 against the new primary triggers an automatic
   rollback to the prior primary.

## 5. Release

A release tag = a CI-green `main` SHA + a release notes PR.

**Release notes** auto-generated from conventional-commit subjects,
grouped by `feat / fix / perf / refactor / docs / chore`. The release
PR pins:
- container image SHA
- model baseline manifest at release time
- SLO budgets in effect

Releases are cut **monthly** by default and **on demand** for security
fixes (HIGH/CRITICAL vuln in a dependency = release within 72 h).

## 6. Observability and on-call

Every release is observable from three surfaces:

| Surface | What | Owner |
|---|---|---|
| Prometheus `/metrics` | request counters, latency histograms, custom `training_samples_total`, `predict_latency_seconds` | `monitoring/observability.py` |
| Grafana dashboards | per-pillar panels: data prep duration, training throughput, predict p50/p99, drift PSI, deployed-model class histogram | `monitoring/grafana/*.json` |
| OTLP traces | per-request span tree (off by default; enabled with `OTEL_EXPORTER_OTLP_ENDPOINT`) | `install_observability` |

Alerts wired to the platform on-call rotation; runbooks live at the URL
embedded in each alert annotation. Three runbooks for the most common
failure modes follow.

## 7. Runbook · Training job stuck

**Symptom.** `POST /api/v1/architecture/train` returned a `run_id`, but
the row in `runs` table stays in `status='running'` for >10× expected
wall time, and no new rows appear in `run_metrics` for the same run.

**Likely causes.**
1. CPU contention with another training run on the same pod.
2. Dataloader hang (worker subprocess died, parent waits on join).
3. `DataParallelSimTrainer` thread deadlock on the gradient barrier.

**Diagnose.**
1. `kubectl exec` into the pod; check `py-spy dump --pid <uvicorn pid>`.
2. Look for threads blocked in
   `pillar2_architecture/trainer.py:DataParallelSimTrainer._average_gradients`
   — that's the barrier and the most common stuck point.
3. `GET /api/v1/architecture/runs/<run_id>` will return the partial
   `epochs` array; a long gap between epochs N and N+1 narrows it to
   "between epoch boundary" (broadcast) vs. "within epoch" (dataloader).

**Mitigate.**
1. `UPDATE runs SET status='failed', error='stuck-by-operator' WHERE id=<run_id>`.
2. Restart the pod; the in-process trainer is non-resumable in the drill
   (intentional — the LLM sibling adds checkpoint resume).
3. Re-submit with `--num-shards 1` to bisect: if the single-shard run
   succeeds, the cause is the multi-shard barrier.

**Prevent.** Add a step-deadline watchdog
(`pillar2_architecture/trainer.py:Trainer._watchdog`) that aborts a step
if no progress is made for 5× rolling mean step time. Already an open
ticket for v0.3.

## 8. Runbook · OOM during training

**Symptom.** `POST /api/v1/architecture/train` returns 500; pod logs
contain `RuntimeError: CUDA out of memory` (or, on the drill, the kernel
OOM-killer killed the uvicorn process and k8s restarted the pod).

**Likely causes.**
1. Batch size too large for the available memory.
2. Gradient accumulation interaction with a long sequence run.
3. Memory leak in `MetricsCollector` (unbounded rolling window).

**Diagnose.**
1. `kubectl describe pod <pod>` → look at `Last Termination State` for OOMKilled.
2. `kubectl top pod` to see the memory peak just before crash.
3. `GET /api/v1/architecture/runs?status=failed` and read the `error`
   column for the last 10 runs — does the OOM correlate with a specific
   `batch_size`?

**Mitigate.**
1. Halve `batch_size` and re-submit. The drill defaults to 64; halve to
   32 on first incidence.
2. If running `distillation/distill` with a teacher + student in
   memory, set `gradient_checkpointing=True` on the teacher forward
   pass to free activation memory.
3. If the OOM is in `MetricsCollector`, restart the pod (the rolling
   window is in-memory) and pin the window size to 500 — already the
   default but verify in the env config.

**Prevent.** Container resource limits set so the OOM-killer fires
before the host swaps; HPA `scaleUp.stabilizationWindowSeconds=0` so a
new pod comes up fast after an eviction.

## 9. Runbook · ONNX export failure

**Symptom.** `POST /api/v1/deployment/export` with `format="onnx"`
returns 500; logs contain one of:
- `torch.onnx.errors.OnnxExporterError: Unsupported op ...`
- `RuntimeError: Failed to export an ONNX attribute ...`
- numerical mismatch in CI (`onnx_top1_match < 0.998`).

**Likely causes.**
1. New layer in a model that uses an op not supported on opset-17.
2. A LoRA-merged model whose merge step left a phantom adapter module
   in `state_dict`.
3. Dynamic-shape input (`opset-17` requires shape inference; a `view`
   with non-constant shape will fail).
4. The PyTorch model produces NaN on the trace input and ORT diverges.

**Diagnose.**
1. Re-export locally with `verbose=True`:
   `torch.onnx.export(model, dummy_input, "out.onnx", verbose=True, opset_version=17)`.
2. Check `state_dict().keys()` for residual LoRA keys
   (`*.lora_A`, `*.lora_B`); if present, the merge didn't fuse.
3. Compare PyTorch and ORT outputs on the same fixed input batch; a
   `>1e-4` divergence usually means a `BatchNorm` or `Dropout` is in
   train mode at export time.
4. Inspect the ONNX graph: `onnx.checker.check_model(onnx.load("out.onnx"))`.

**Mitigate.**
1. If the failure is an unsupported op, fall back to TorchScript export
   for this `run_id` (set `format="torchscript"` on the export request);
   that path uses `torch.jit.script` which has wider op coverage.
2. If the failure is residual LoRA keys, re-run
   `POST /api/v1/distillation/lora/merge` for the same source run;
   the merge endpoint is idempotent.
3. If the failure is a NaN, re-train the source model with
   `lr` halved and re-export.

**Prevent.**
- CI's model-accuracy regression already checks
  `onnx_top1_match >= 0.998` — keep that gate green.
- Pin `opset_version=17` and `dynamic_axes=None` for the drill
  workload; the drill's input shape is fixed at `(1,1,28,28)`.
- Add a pre-export sanity check that the source `state_dict` contains
  no key matching `*.lora_*`. Open ticket for v0.3.

## 10. Glossary of links

- Source: `mlplatform/`
- API: `mlplatform/api/app.py`
- Pillars: `mlplatform/pillar{1..4}_*`
- CLI: `mlplatform/cli/app.py`
- Docker: `deploy/Dockerfile`
- K8s manifests: `deploy/k8s/`
- Prometheus + Grafana: `monitoring/`
- Load test: `loadtest/locustfile.py`
- Smoke test: `scripts/smoke_test.sh`
- Tests: `tests/{unit,api,regression}/`
