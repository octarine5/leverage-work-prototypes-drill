# p21 Model Training Platform — Design Doc

Companion to `PROPOSAL.md`. Covers the four engineering anchors:
**(1) Service KPIs** · **(2) Interface** · **(3) Modules** · **(4) Key design decisions**.

This document describes the **prototype-drill** four-pillar pipeline (`mlplatform/pillar1_data` → `pillar2_architecture` → `pillar3_distillation` → `pillar4_deployment`) that exercises the same production-readiness scaffold the LLM-scale sibling project (`ml-training-platform`) inherits.

## 1. Service KPIs (SLOs / SLIs)

| Tier | Metric | Target | Measurement | Error budget | Alert at |
|---|---|---|---|---|---|
| Latency | p50 `POST /api/v1/architecture/train` submission | < 150 ms | `http_request_duration_seconds{path="/api/v1/architecture/train",quantile="0.5"}` | — | p50 > 300 ms for 5 min |
| Latency | p99 `POST /api/v1/architecture/train` submission | < 500 ms | `http_request_duration_seconds{path="/api/v1/architecture/train",quantile="0.99"}` | 0.1% requests | p99 > 500 ms for 10 min |
| Latency | p99 `POST /api/v1/deployment/predict` | < 100 ms | `http_request_duration_seconds{path="/api/v1/deployment/predict",quantile="0.99"}` | 0.1% requests | p99 > 200 ms for 10 min |
| Throughput | training samples per second per shard | ≥ 5,000 samples/s on MNIST CPU (`DataParallelSimTrainer`, 2 shards) | custom counter `training_samples_total` / interval | — | < 80% of target for 10 min |
| Throughput | sustained inference RPS per pod | ≥ 50 RPS | `rate(http_requests_total{path="/api/v1/deployment/predict"}[1m])` | — | < 80% of target for 10 min |
| Saturation | GPU / CPU util during training | ≥ 80% sustained (target — drill uses CPU since MNIST is small) | `avg(rate(container_cpu_usage_seconds_total[1m]))` | — | < 60% for 10 min (under-utilized) or > 95% for 10 min (saturated) |
| Distributed | multi-shard scaling efficiency (`DataParallelSimTrainer`) | ≥ 75% (i.e. 2-shard wall time ≤ 67% of 1-shard) | derived from epoch-time metric per-shard-count run | — | < 60% for two consecutive runs |
| Availability | success rate (5xx-excluded) | ≥ 99.9% | `1 - rate(http_requests_total{status=~"5.."}[5m]) / rate(http_requests_total[5m])` | 43 min/month | < 99.5% for 5 min |
| Cost | $ per converged distilled student model | < $0.40 indexed vs. notebook baseline (-60%) | `(cpu-sec × $cpu) + (gpu-sec × $gpu) + (storage-GB × $storage)` per run | — | > $0.60 for a single converged model |
| Freshness (drift) | PSI window lag | < 30 s | `data_freshness_seconds` from `pillar4_deployment/monitor.py` | — | > 60 s for 5 min |

**SLO derivation.** p99 submission < 500 ms is set by the user-perceptible threshold for a synchronous "start a job" REST call — beyond half a second, operators reach for refresh. p99 predict < 100 ms keeps the drill in the band where a downstream inference loop can stay under 200 ms with one model hop + network. GPU/CPU util ≥ 80% comes from the cost target: the -60% training-cost claim in `PROPOSAL.md` only holds if compute isn't sitting idle. Scaling efficiency ≥ 75% is the standard threshold for distributed training to be "worth it" — below that, you spend more on coordination than you save on parallelism. 99.9% availability matches downstream consumer expectations (one rolling-deploy blip / month budget).

## 2. Interface

### 2.1 REST API (OpenAPI summary)

Entry point: `uvicorn mlplatform.api.app:app` (also via `platform server` CLI). Full schema lives at `/openapi.json` and `/docs`.

| Method | Path | Purpose | Request | Response | Errors |
|---|---|---|---|---|---|
| GET  | `/health`  | Liveness | — | `{"status":"ok"}` | 503 |
| GET  | `/readiness` | Readiness (artifacts dir reachable, DB up) | — | `{"status":"ok","artifacts_dir":"…","artifacts_exist":true}` | 503 |
| GET  | `/metrics` | Prometheus exposition (added via `install_observability`) | — | text/plain | — |
| POST | `/api/v1/data/prepare` | Download MNIST and split | `{batch_size:int, val_split:float}` | `{status:"ready", train_batches:int, ...}` | 5xx upstream |
| GET  | `/api/v1/data/profile` | Dataset statistics | query: `batch_size` | `{mean, std, class_distribution, ...}` | 404 if data not prepared |
| POST | `/api/v1/architecture/train` | Train teacher or student (`SingleTrainer` or `DataParallelSimTrainer`) | `TrainRequest` (model_type, epochs, lr, batch_size, distributed, num_shards) | `{run_id, epochs:[{train_loss,val_acc,…}], checkpoint_path}` | 4xx validation, 5xx training failure |
| GET  | `/api/v1/architecture/runs/{run_id}` | Run detail + per-step metrics | path: run_id | `{run_id, status, config, metrics:[…]}` | 404 |
| GET  | `/api/v1/architecture/runs/{run_id}/weights` | Weight stats per layer (for inspection) | path: run_id | `{param_counts:{…}, weight_stats:[…]}` | 404 |
| POST | `/api/v1/distillation/distill` | KD train: teacher (frozen) → student | `DistillRequest` (teacher_run_id, temperature, alpha, …) | `{run_id, epochs:[{kd_loss,ce_loss,total_loss,val_acc}], checkpoint_path}` | 404 teacher checkpoint, 4xx |
| POST | `/api/v1/distillation/finetune` | LoRA fine-tune a student | `FineTuneRequest` (base_run_id, target_modules, rank, alpha, …) | `{run_id, …, lora_stats}` | 404 base checkpoint |
| GET  | `/api/v1/distillation/lora/inspect` | Trainable-ratio report | query: run_id | `{lora_stats:{base_params, lora_params, trainable_ratio_pct}}` | 404 |
| POST | `/api/v1/distillation/lora/merge` | Merge LoRA into base, save new checkpoint | query: run_id | `{merged_run_id, checkpoint_path}` | 404 |
| POST | `/api/v1/deployment/export` | TorchScript / ONNX export + register | `ExportRequest` (run_id, format) | `{deployed_model_id, format, path}` | 404 |
| POST | `/api/v1/deployment/predict` | Inference on a base64 PNG | `PredictRequest` (deployed_model_id, image_b64) | `{class_id, confidence, latency_ms}` | 404 |
| GET  | `/api/v1/deployment/monitor/{deployed_model_id}/metrics` | Latency + class distribution | path | `{latency:{p50,p99,…}, prediction_distribution:{…}}` | 404 |
| GET  | `/api/v1/deployment/monitor/{deployed_model_id}/drift` | PSI drift report | query: window | `{psi:float, drifted:bool, …}` | 404 |

### 2.2 Event interface

Not used in the drill — all operations are synchronous REST. The LLM sibling adds a Kafka topic for training-event fan-out.

### 2.3 Backwards-compatibility policy

- Additive only within `/api/v1` (new optional fields OK, no field removals).
- Deprecation window: 1 release / 90 days.
- Breaking changes go via `/api/v2/` prefix; v1 stays live for at least 1 minor.

## 3. Module map

```
mlplatform/
├── api/
│   ├── app.py                          # FastAPI factory; mounts /health, /readiness, observability
│   ├── deps.py                         # FastAPI dependency injection (DB session)
│   └── routers/
│       ├── data.py                     # Pillar 1 routes: prepare / profile / sample / status
│       ├── architecture.py             # Pillar 2: train / runs / weights / compare
│       ├── distillation.py             # Pillar 3: distill / finetune / lora inspect+merge
│       └── deployment.py               # Pillar 4: export / predict / monitor / drift
├── cli/
│   ├── app.py                          # Typer entry: `platform`. Mounts data/arch/distill/deploy + `server`, `status`
│   ├── data_cmd.py                     # `platform data prepare|profile`
│   ├── arch_cmd.py                     # `platform arch train|inspect`
│   ├── distill_cmd.py                  # `platform distill run|finetune|inspect-lora`
│   └── deploy_cmd.py                   # `platform deploy export|predict|monitor`
├── pillar1_data/
│   ├── dataset.py                      # get_mnist_loaders, get_subset_loaders
│   ├── transforms.py                   # train/eval transforms
│   └── profiler.py                     # profile_dataset → DatasetProfile
├── pillar2_architecture/
│   ├── teacher.py                      # TeacherCNN (larger)
│   ├── student.py                      # StudentCNN (~5× smaller)
│   ├── trainer.py                      # SingleTrainer + DataParallelSimTrainer (threaded shard fleet)
│   ├── inspector.py                    # count_parameters, get_weight_stats
│   └── weight_distributor.py           # broadcast/average primitives for the distributed sim
├── pillar3_distillation/
│   ├── kd_loss.py                      # KnowledgeDistillationLoss(T, α)
│   ├── distiller.py                    # DistillationTrainer
│   ├── lora.py                         # LoRALayer, inject_lora, merge_lora, get_lora_param_count
│   └── fine_tuner.py                   # FineTuner orchestrates LoRA + train + optional merge
├── pillar4_deployment/
│   ├── exporter.py                     # TorchScript + ONNX export
│   ├── predictor.py                    # Loads exported model, runs inference
│   ├── monitor.py                      # MetricsCollector — latency, class dist, PSI
│   └── drift_detector.py               # PSI calculation
├── config.py                           # pydantic-settings Settings (env_prefix=PLATFORM_)
├── database.py                         # SQLAlchemy engine + WAL pragma
└── models_db.py                        # Experiment, Run, Metric, DeployedModel, PredictionLog
```

| Module | Responsibility | Stable contract | Notes |
|---|---|---|---|
| `api/routers/*` | HTTP serialization, request validation, auth (none in drill) | HTTP path → handler signature; Pydantic request/response classes | Thin — no business logic; delegates to pillar modules |
| `pillar1_data` | Dataset loading, transforms, profiling | `get_mnist_loaders(data_dir, batch_size, val_split) → (train, val, test)` | DataLoader contract pinned to torchvision |
| `pillar2_architecture` | Model definitions + training orchestration | `BaseTrainer.train(train, val) → TrainResult(run_id, epochs, checkpoint_path)`; `count_parameters(model) → dict` | Both single-device and distributed-sim share the base |
| `pillar3_distillation` | KD loss + LoRA adapter injection/merge | `DistillationTrainer.distill(...) → DistillResult`; `inject_lora(model, target_modules, rank, alpha)`; `merge_lora(model)` | LoRA target lookup is dotted-path; only nn.Linear is replaced |
| `pillar4_deployment` | Export + serve + monitor | `export_model(model, run_id, fmt, output_dir) → Path`; `Predictor.predict(path, format, tensor) → response` | `_predictor` is a module-level singleton in `routers/deployment.py` |
| `config.py` | env-driven settings | `settings.artifacts_dir`, `settings.db_url`, `settings.kd_temperature`, … | env prefix `PLATFORM_` |
| `database.py` | SQLAlchemy session factory | `SessionLocal`, `get_db()` generator | SQLite + WAL in drill; switch URL for Postgres |
| `models_db.py` | ORM tables | column shapes (additive only) | All FK to `Run.id` (UUID string) |

Dependency direction: `cli / api/routers → pillar* → config / database / models_db`. No back-edges; pillars never import from `api` or `cli`.

## 4. Key design decisions (ADR-lite)

### ADR-001 — Four-pillar split (data / architecture / distillation / deployment) over one big trainer

- **Context.** A monolithic training script ("data + model + KD + LoRA + export + serve") quickly grows past 2k LOC and becomes the place every contributor breaks something else. We need each pillar to be independently testable, individually CLI-callable, and re-orderable in CI.
- **Options considered.**
  1. One `Trainer` class with knobs for everything (KD on/off, LoRA on/off, export on/off).
  2. Step DAG (Airflow / Prefect / Dagster) with each pillar as a task.
  3. Four packages, each owning one pillar; the CLI + API are the only orchestration layer.
- **Decision.** Option 3 (four packages). Each pillar has its own module folder, its own test file (`tests/test_pillar*_*.py`), its own CLI subcommand (`platform data|arch|distill|deploy`), and its own router (`api/routers/{data,architecture,distillation,deployment}.py`).
- **Trade-off accepted.** A bit of boilerplate (each pillar repeats Run/Metric DB write pattern). We gain: every pillar is independently demoable, testable, and replaceable; new contributors learn one pillar at a time.
- **Reversal cost.** Medium. If we ever go to a full DAG runner, the pillars become tasks; the contract surface (TrainResult, DistillResult, ExportRequest) is already DAG-friendly.

### ADR-002 — Knowledge distillation + LoRA fine-tune as separate pillars (not one "post-train" pillar)

- **Context.** KD and LoRA are both "make a smaller / cheaper model from a bigger one", but they're operationally different: KD needs the teacher loaded and frozen during training; LoRA needs the base loaded and *its weights frozen* during fine-tune. Combining them in one trainer means one orchestration class that has to know both — and the failure modes (teacher OOM vs. LoRA target-not-found) bleed into the same error path.
- **Options considered.**
  1. One `PostTrainer` that takes a `mode = "kd" | "lora" | "kd+lora"`.
  2. Two trainers (`DistillationTrainer`, `FineTuner`), with `FineTuner` consuming the output of `DistillationTrainer` via `run_id`.
  3. Functional composition: `kd(...)` then `lora(...)` as free functions; the CLI threads run_ids.
- **Decision.** Option 2. `DistillationTrainer` saves a student checkpoint (`run_id.pt`), and `FineTuner(base_run_id=…)` consumes it. The CLI smoke test (`scripts/smoke_test.sh` steps 4 and 5) shows the chain.
- **Trade-off accepted.** Each step writes/reads a checkpoint to disk — extra I/O. We gain: each step is rerunnable in isolation, the DB carries the audit trail (run_id of distilled → run_id of LoRA-tuned → run_id of merged), and a failed LoRA fine-tune doesn't lose the distilled student.
- **Reversal cost.** Low. The two trainers share no class state — collapsing them into one is mechanical.

### ADR-003 — `DataParallelSimTrainer` uses Python threads, not multiprocessing or real DDP

- **Context.** The drill needs to *demonstrate* distributed-training semantics (broadcast → shard forward/backward → grad-average → optimizer step) without requiring multiple GPUs or even multiple processes. We need to make the pattern visible to new joiners and testable in a single `pytest` run.
- **Options considered.**
  1. Real `torch.nn.parallel.DistributedDataParallel` with `torch.distributed.launch` — requires NCCL or Gloo, requires multiple processes, hard to test on a laptop.
  2. `torch.multiprocessing.spawn` — multi-process but heavyweight startup; can't reuse the same DB session.
  3. `threading.Thread` — single-process, shared memory, easy to test; gives up CPU parallelism due to GIL but preserves the *coordination pattern*.
- **Decision.** Option 3 (`threading.Thread` in `pillar2_architecture/trainer.py:DataParallelSimTrainer._shard_forward_backward`). The drill's goal is to teach the all-reduce pattern, not to be the fastest CPU trainer.
- **Trade-off accepted.** No actual CPU parallelism (GIL); the +50% util claim in `PROPOSAL.md` is against a serial baseline only, not against single-threaded. The LLM-scale sibling uses real DDP.
- **Reversal cost.** Medium. The shard fleet abstraction (`_broadcast`, `_shard_forward_backward`, `_average_gradients`) is shaped to be swappable for `DistributedDataParallel` — the public method signatures don't change.

### ADR-004 — TorchScript + ONNX dual-export instead of TorchScript-only

- **Context.** Production consumers come in two flavors: PyTorch-native services (which prefer TorchScript for zero-conversion deploy) and language-agnostic services (which want ONNX for runtime portability — onnxruntime in C++, JavaScript, .NET, etc.). Picking one excludes a real internal customer.
- **Options considered.**
  1. TorchScript only — simpler, matches PyTorch lifecycle.
  2. ONNX only — language-agnostic but loses tracing/scripting fidelity for control-flow.
  3. Both, behind an `ExportFormat` enum, picked at export time.
- **Decision.** Option 3. `pillar4_deployment/exporter.py:export_model(model, run_id, fmt, output_dir)` takes `ExportFormat.TORCHSCRIPT` or `ExportFormat.ONNX`. The CLI exposes both via `platform deploy export --format {torchscript|onnx}`.
- **Trade-off accepted.** Two code paths to maintain in the exporter and predictor; two storage-format edge cases (TorchScript binary vs. ONNX protobuf). We gain: any consumer can pick the format that matches its runtime without an extra conversion job.
- **Reversal cost.** Low. If one format is never picked, deprecate the route; existing checkpoints stay re-exportable.

## 5. Failure modes & mitigations

| Failure | Detection | Mitigation | Owner |
|---|---|---|---|
| Teacher checkpoint missing (referenced by run_id but file deleted) | 404 in `/distillation/distill` | Pre-flight existence check (already in router); GC policy keeps last 100 checkpoints | service |
| `DataParallelSimTrainer` shard thread crashes silently | `shard_results[i] is None` after `t.join()` | Add `t.exception()` propagation + per-shard timeout; alert on `training_shard_failures_total` counter | platform |
| LoRA inject_lora targets a non-Linear module → silent no-op | Trainable-param ratio drops to 0 in `inspect_lora` | `inject_lora` raises if no targets matched (TODO in code today); CI test in `tests/test_pillar3_distill.py` enforces ratio > 0 | ML |
| ONNX opset mismatch on `predict` (newer runtime can't load older export) | 5xx with onnxruntime error | `Predictor` catches `InvalidGraph` and triggers re-export via `export_model(..., fmt=ExportFormat.ONNX)` | service |
| SQLite write contention under load (`metrics` insert during concurrent training) | latency p99 spike on `/architecture/train` | WAL journal mode (already set in `database.py`); Postgres swap when concurrent runs > 4 | platform |
| MNIST mirror outage on `data prepare` | 5xx on `/data/prepare`; smoke test fails step [1/7] | Cache the dataset in `PLATFORM_MNIST_DATA_DIR`; `--use-cache` flag (TODO) | data |
| Drift PSI false-positive on cold start (no reference yet) | first 500 predictions yield NaN PSI | `reset-reference` endpoint already exists; alert suppressed until window ≥ 500 | ML |
| Pod OOM during teacher training on small node | `container_oom_events_total` increment | Bump `resources.limits.memory` in `deploy/k8s/deployment.yaml`; add gradient checkpointing flag to TrainRequest | platform |

## 6. Open questions

- Should the prototype's `DataParallelSimTrainer` be replaced with a real `torch.distributed` launcher once a multi-GPU CI machine is available, or kept as the "teaching" reference and a new `DistributedTrainer` added next to it?
- Do we want a `/api/v1/distillation/finetune` async variant (return 202 + poll `/runs/{id}`) for fine-tunes that exceed ~30s?
- ONNX opset pinning policy: pin per-export, or upgrade the platform default each minor release?
- Drift reference: per-deployed-model rolling window (current) vs. fixed historical baseline snapshotted at deploy time?

---
*Last updated: 2026-05-21. Owner: ML Platform team.*
