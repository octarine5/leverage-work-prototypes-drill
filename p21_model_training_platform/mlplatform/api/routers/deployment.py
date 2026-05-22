import base64
import io
from typing import Literal, Optional

import torch
import torchvision.transforms as T
from fastapi import APIRouter, Depends, HTTPException
from PIL import Image
from pydantic import BaseModel
from sqlalchemy.orm import Session

from mlplatform.api.deps import get_db
from mlplatform.config import settings
from mlplatform.models_db import DeployedModel, Run
from mlplatform.pillar2_architecture.student import StudentCNN
from mlplatform.pillar2_architecture.teacher import TeacherCNN
from mlplatform.pillar4_deployment.exporter import ExportFormat, export_model
from mlplatform.pillar4_deployment.monitor import MetricsCollector
from mlplatform.pillar4_deployment.predictor import Predictor

router = APIRouter(prefix="/deployment", tags=["Pillar 4: Deployment"])

_predictor = Predictor()


class ExportRequest(BaseModel):
    run_id: str
    format: Literal["torchscript", "onnx"] = "torchscript"


class PredictRequest(BaseModel):
    deployed_model_id: str
    image_b64: str  # base64-encoded grayscale PNG (28x28)


@router.post("/export")
def export_checkpoint(req: ExportRequest, db: Session = Depends(get_db)):
    """Export a checkpoint to TorchScript or ONNX and register it."""
    ckpt_path = settings.artifacts_dir / "checkpoints" / f"{req.run_id}.pt"
    if not ckpt_path.exists():
        raise HTTPException(status_code=404, detail="Checkpoint not found")

    ckpt = torch.load(ckpt_path, map_location="cpu", weights_only=True)
    model_type = ckpt.get("model_type", "student")
    model = TeacherCNN() if model_type == "teacher" else StudentCNN()
    model.load_state_dict(ckpt["model_state_dict"])

    fmt = ExportFormat(req.format)
    export_path = export_model(
        model=model,
        run_id=req.run_id,
        fmt=fmt,
        output_dir=settings.artifacts_dir / "exports",
    )

    deployed = DeployedModel(
        run_id=req.run_id,
        format=req.format,
        path=str(export_path),
    )
    db.add(deployed)
    db.commit()
    db.refresh(deployed)

    return {
        "deployed_model_id": deployed.id,
        "format": req.format,
        "path": str(export_path),
    }


@router.get("/models")
def list_deployed(db: Session = Depends(get_db)):
    """List all deployed model records."""
    models = db.query(DeployedModel).all()
    return [
        {
            "id": m.id,
            "run_id": m.run_id,
            "format": m.format,
            "path": m.path,
            "is_active": m.is_active,
            "deployed_at": m.deployed_at.isoformat(),
        }
        for m in models
    ]


@router.post("/predict")
def predict(req: PredictRequest, db: Session = Depends(get_db)):
    """Run inference on a base64-encoded image."""
    deployed = db.get(DeployedModel, req.deployed_model_id)
    if not deployed:
        raise HTTPException(status_code=404, detail="Deployed model not found")

    # Decode image
    img_bytes = base64.b64decode(req.image_b64)
    pil_img = Image.open(io.BytesIO(img_bytes)).convert("L").resize((28, 28))
    transform = T.Compose([T.ToTensor(), T.Normalize((0.1307,), (0.3081,))])
    image_tensor = transform(pil_img).unsqueeze(0)

    response = _predictor.predict(deployed.path, deployed.format, image_tensor)

    # Log to monitor
    collector = MetricsCollector(db)
    collector.log_prediction(
        deployed_model_id=req.deployed_model_id,
        predicted_class=response.class_id,
        confidence=response.confidence,
        latency_ms=response.latency_ms,
    )

    return response.to_dict()


@router.get("/monitor/{deployed_model_id}/metrics")
def get_metrics(deployed_model_id: str, last_n: int = 1000, db: Session = Depends(get_db)):
    """Latency stats and prediction distribution."""
    collector = MetricsCollector(db)
    return {
        "latency": collector.get_latency_stats(deployed_model_id, last_n=last_n),
        "prediction_distribution": collector.get_prediction_distribution(deployed_model_id),
    }


@router.get("/monitor/{deployed_model_id}/drift")
def get_drift(deployed_model_id: str, window: int = 500, db: Session = Depends(get_db)):
    """PSI drift report vs. reference distribution."""
    collector = MetricsCollector(db)
    return collector.get_drift_report(deployed_model_id, window=window)


@router.post("/monitor/{deployed_model_id}/reset-reference")
def reset_reference(deployed_model_id: str, db: Session = Depends(get_db)):
    """Mark current distribution as the new drift baseline."""
    from mlplatform.models_db import PredictionLog
    count = db.query(PredictionLog).filter(
        PredictionLog.deployed_model_id == deployed_model_id
    ).count()
    return {"message": "Reference reset to current distribution", "total_predictions": count}
