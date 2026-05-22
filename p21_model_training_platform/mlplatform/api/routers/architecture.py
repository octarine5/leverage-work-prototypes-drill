from typing import Literal, Optional

import torch
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from mlplatform.api.deps import get_db
from mlplatform.config import settings
from mlplatform.models_db import Run, Metric
from mlplatform.pillar1_data.dataset import get_mnist_loaders
from mlplatform.pillar2_architecture.inspector import count_parameters, get_weight_stats
from mlplatform.pillar2_architecture.student import StudentCNN
from mlplatform.pillar2_architecture.teacher import TeacherCNN
from mlplatform.pillar2_architecture.trainer import DataParallelSimTrainer, SingleTrainer
from mlplatform.pillar2_architecture.weight_distributor import WeightDistributor

router = APIRouter(prefix="/architecture", tags=["Pillar 2: Architecture"])


class TrainRequest(BaseModel):
    model_type: Literal["teacher", "student"] = "teacher"
    epochs: int = 3
    lr: float = 1e-3
    batch_size: int = 64
    distributed: bool = False
    num_shards: int = 2


@router.post("/train")
def train_model(req: TrainRequest, db: Session = Depends(get_db)):
    """Train teacher or student model (optionally with distributed sim)."""
    settings.ensure_dirs()
    model = TeacherCNN() if req.model_type == "teacher" else StudentCNN()
    train_loader, val_loader, _ = get_mnist_loaders(
        data_dir=settings.mnist_data_dir,
        batch_size=req.batch_size,
    )

    if req.distributed:
        trainer = DataParallelSimTrainer(
            model=model, epochs=req.epochs, lr=req.lr,
            db=db, model_type=req.model_type, num_shards=req.num_shards,
        )
    else:
        trainer = SingleTrainer(model=model, epochs=req.epochs, lr=req.lr, db=db, model_type=req.model_type)

    result = trainer.train(train_loader, val_loader)
    return result.to_dict()


@router.get("/runs")
def list_runs(db: Session = Depends(get_db)):
    """List all architecture training runs."""
    runs = db.query(Run).all()
    return [
        {
            "run_id": r.id,
            "status": r.status,
            "config": r.config,
            "started_at": r.started_at.isoformat() if r.started_at else None,
            "finished_at": r.finished_at.isoformat() if r.finished_at else None,
        }
        for r in runs
    ]


@router.get("/runs/{run_id}")
def get_run(run_id: str, db: Session = Depends(get_db)):
    """Full run detail with per-step metrics."""
    run = db.get(Run, run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    metrics = db.query(Metric).filter(Metric.run_id == run_id).order_by(Metric.step).all()
    return {
        "run_id": run.id,
        "status": run.status,
        "config": run.config,
        "metrics": [{"name": m.name, "value": m.value, "step": m.step} for m in metrics],
    }


@router.get("/runs/{run_id}/weights")
def get_run_weights(run_id: str, db: Session = Depends(get_db)):
    """Weight statistics for a saved checkpoint."""
    checkpoint_path = settings.artifacts_dir / "checkpoints" / f"{run_id}.pt"
    if not checkpoint_path.exists():
        raise HTTPException(status_code=404, detail="Checkpoint not found")

    ckpt = torch.load(checkpoint_path, map_location="cpu", weights_only=True)
    model_type = ckpt.get("model_type", "teacher")
    model = TeacherCNN() if model_type == "teacher" else StudentCNN()
    model.load_state_dict(ckpt["model_state_dict"])

    stats = get_weight_stats(model)
    param_counts = count_parameters(model)
    return {
        "run_id": run_id,
        "model_type": model_type,
        "param_counts": param_counts,
        "weight_stats": [s.to_dict() for s in stats],
    }


@router.post("/distribute")
def demo_distribute(req: TrainRequest, db: Session = Depends(get_db)):
    """Run DataParallelSimTrainer (always distributed)."""
    req.distributed = True
    return train_model(req, db)


@router.get("/models")
def list_models():
    """Compare TeacherCNN vs StudentCNN param counts and architectures."""
    teacher = TeacherCNN()
    student = StudentCNN()
    return {
        "teacher": {
            "name": "TeacherCNN",
            "params": count_parameters(teacher),
            "architecture": str(teacher),
        },
        "student": {
            "name": "StudentCNN",
            "params": count_parameters(student),
            "architecture": str(student),
        },
    }


@router.get("/compare")
def compare_runs(run_a: str, run_b: str, db: Session = Depends(get_db)):
    """Compare two runs side-by-side."""
    def run_summary(run_id: str) -> dict:
        run = db.get(Run, run_id)
        if not run:
            return {"error": "not found"}
        metrics = db.query(Metric).filter(Metric.run_id == run_id).all()
        by_name: dict = {}
        for m in metrics:
            by_name.setdefault(m.name, []).append(m.value)
        final = {k: v[-1] for k, v in by_name.items() if v}
        return {"config": run.config, "final_metrics": final}

    return {"run_a": run_summary(run_a), "run_b": run_summary(run_b)}
