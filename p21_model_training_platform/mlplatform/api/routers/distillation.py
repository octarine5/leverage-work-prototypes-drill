from typing import Optional

import torch
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from mlplatform.api.deps import get_db
from mlplatform.config import settings
from mlplatform.models_db import Run, Metric
from mlplatform.pillar1_data.dataset import get_mnist_loaders, get_subset_loaders
from mlplatform.pillar2_architecture.student import StudentCNN
from mlplatform.pillar2_architecture.teacher import TeacherCNN
from mlplatform.pillar3_distillation.distiller import DistillationTrainer
from mlplatform.pillar3_distillation.fine_tuner import FineTuner
from mlplatform.pillar3_distillation.lora import get_lora_param_count, inject_lora

router = APIRouter(prefix="/distillation", tags=["Pillar 3: Distillation"])


class DistillRequest(BaseModel):
    teacher_run_id: str
    temperature: float = 4.0
    alpha: float = 0.7
    epochs: int = 3
    lr: float = 1e-3
    batch_size: int = 64


class FineTuneRequest(BaseModel):
    base_run_id: str
    target_modules: list[str] = ["fc1", "fc2"]
    rank: int = 4
    alpha: float = 16.0
    epochs: int = 2
    lr: float = 5e-4
    subset_classes: Optional[list[int]] = None
    merge_after: bool = True


@router.post("/distill")
def run_distillation(req: DistillRequest, db: Session = Depends(get_db)):
    """Train student via knowledge distillation from a teacher checkpoint."""
    teacher_path = settings.artifacts_dir / "checkpoints" / f"{req.teacher_run_id}.pt"
    if not teacher_path.exists():
        raise HTTPException(status_code=404, detail="Teacher checkpoint not found")

    ckpt = torch.load(teacher_path, map_location="cpu", weights_only=True)
    teacher = TeacherCNN()
    teacher.load_state_dict(ckpt["model_state_dict"])
    student = StudentCNN()

    train_loader, val_loader, _ = get_mnist_loaders(
        data_dir=settings.mnist_data_dir,
        batch_size=req.batch_size,
    )

    trainer = DistillationTrainer(
        teacher=teacher,
        student=student,
        temperature=req.temperature,
        alpha=req.alpha,
        epochs=req.epochs,
        lr=req.lr,
        db=db,
    )
    result = trainer.distill(train_loader, val_loader)
    return result.to_dict()


@router.post("/finetune")
def run_finetune(req: FineTuneRequest, db: Session = Depends(get_db)):
    """Fine-tune a student checkpoint with LoRA adapters."""
    base_path = settings.artifacts_dir / "checkpoints" / f"{req.base_run_id}.pt"
    if not base_path.exists():
        raise HTTPException(status_code=404, detail="Base checkpoint not found")

    if req.subset_classes:
        train_loader, val_loader = get_subset_loaders(
            data_dir=settings.mnist_data_dir,
            classes=req.subset_classes,
        )
    else:
        train_loader, val_loader, _ = get_mnist_loaders(data_dir=settings.mnist_data_dir)

    tuner = FineTuner(
        base_checkpoint=req.base_run_id,
        target_modules=req.target_modules,
        rank=req.rank,
        alpha=req.alpha,
        epochs=req.epochs,
        lr=req.lr,
        merge_after=req.merge_after,
        db=db,
    )
    result = tuner.fine_tune(train_loader, val_loader)
    return result.to_dict()


@router.get("/runs")
def list_distill_runs(db: Session = Depends(get_db)):
    """List distillation and fine-tuning runs."""
    runs = db.query(Run).all()
    distill_runs = [
        r for r in runs
        if r.config and r.config.get("type") in ("distillation", "lora_finetune")
    ]
    return [
        {
            "run_id": r.id,
            "type": r.config.get("type"),
            "status": r.status,
            "config": r.config,
        }
        for r in distill_runs
    ]


@router.get("/runs/{run_id}/loss-curve")
def get_loss_curve(run_id: str, db: Session = Depends(get_db)):
    """Per-step KD loss, CE loss, total loss for a distillation run."""
    metrics = db.query(Metric).filter(Metric.run_id == run_id).order_by(Metric.step).all()
    if not metrics:
        raise HTTPException(status_code=404, detail="No metrics found for this run")

    by_step: dict[int, dict] = {}
    for m in metrics:
        by_step.setdefault(m.step, {})[m.name] = m.value

    return {"run_id": run_id, "steps": [{"step": s, **v} for s, v in sorted(by_step.items())]}


@router.get("/lora/inspect")
def inspect_lora(run_id: str, db: Session = Depends(get_db)):
    """Show LoRA param count and trainable ratio for a fine-tuned checkpoint."""
    ckpt_path = settings.artifacts_dir / "checkpoints" / f"{run_id}.pt"
    if not ckpt_path.exists():
        raise HTTPException(status_code=404, detail="Checkpoint not found")

    run = db.get(Run, run_id)
    config = run.config if run else {}

    ckpt = torch.load(ckpt_path, map_location="cpu", weights_only=True)
    model = StudentCNN()
    model.load_state_dict(ckpt["model_state_dict"])

    # Re-inject LoRA to show its effect (before merge)
    target_modules = config.get("target_modules", ["fc1", "fc2"])
    rank = config.get("rank", 4)
    alpha_scale = config.get("alpha", 16.0)
    inject_lora(model, target_modules, rank=rank, alpha=alpha_scale)
    stats = get_lora_param_count(model)

    return {"run_id": run_id, "config": config, "lora_stats": stats}


@router.post("/lora/merge")
def merge_lora_checkpoint(run_id: str, db: Session = Depends(get_db)):
    """Merge LoRA weights into base and save a clean checkpoint."""
    from mlplatform.pillar3_distillation.lora import merge_lora
    import uuid

    ckpt_path = settings.artifacts_dir / "checkpoints" / f"{run_id}.pt"
    if not ckpt_path.exists():
        raise HTTPException(status_code=404, detail="Checkpoint not found")

    run = db.get(Run, run_id)
    config = run.config if run else {}

    ckpt = torch.load(ckpt_path, map_location="cpu", weights_only=True)
    model = StudentCNN()
    model.load_state_dict(ckpt["model_state_dict"])

    target_modules = config.get("target_modules", ["fc1", "fc2"])
    rank = config.get("rank", 4)
    alpha_scale = config.get("alpha", 16.0)
    inject_lora(model, target_modules, rank=rank, alpha=alpha_scale)
    model = merge_lora(model)

    new_run_id = str(uuid.uuid4())
    merged_path = settings.artifacts_dir / "checkpoints" / f"{new_run_id}.pt"
    torch.save({"model_type": "student", "merged": True, "model_state_dict": model.state_dict()}, merged_path)

    return {"merged_run_id": new_run_id, "checkpoint_path": str(merged_path)}
