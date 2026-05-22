import uuid
from datetime import datetime
from pathlib import Path

import torch
import torch.nn as nn
from torch.utils.data import DataLoader

from mlplatform.config import settings
from mlplatform.models_db import Run, Metric
from mlplatform.pillar2_architecture.student import StudentCNN
from mlplatform.pillar2_architecture.teacher import TeacherCNN
from mlplatform.pillar3_distillation.kd_loss import KnowledgeDistillationLoss


class DistillResult:
    def __init__(self, run_id: str, epochs: list[dict], checkpoint_path: Path):
        self.run_id = run_id
        self.epochs = epochs
        self.checkpoint_path = checkpoint_path

    def to_dict(self) -> dict:
        return {
            "run_id": self.run_id,
            "epochs": self.epochs,
            "checkpoint_path": str(self.checkpoint_path),
        }


class DistillationTrainer:
    """
    Trains a StudentCNN using soft labels from a frozen TeacherCNN.

    Per batch:
    1. teacher.eval() forward → soft logits (no grad)
    2. student.train() forward → student logits
    3. KDLoss(student_logits, teacher_logits, labels)
    4. Backward on student only
    5. Log kd_loss, ce_loss, total per epoch
    """

    def __init__(
        self,
        teacher: TeacherCNN,
        student: StudentCNN,
        temperature: float = 4.0,
        alpha: float = 0.7,
        epochs: int = 3,
        lr: float = 1e-3,
        db=None,
    ):
        self.teacher = teacher
        self.student = student
        self.kd_loss = KnowledgeDistillationLoss(temperature=temperature, alpha=alpha)
        self.epochs = epochs
        self.optimizer = torch.optim.Adam(student.parameters(), lr=lr)
        self.db = db

    def distill(self, train_loader: DataLoader, val_loader: DataLoader) -> DistillResult:
        run_id = str(uuid.uuid4())
        if self.db is not None:
            run = Run(
                id=run_id,
                status="running",
                config={
                    "type": "distillation",
                    "temperature": self.kd_loss.T,
                    "alpha": self.kd_loss.alpha,
                    "epochs": self.epochs,
                },
            )
            self.db.add(run)
            self.db.commit()

        self.teacher.eval()
        epoch_results = []

        for epoch in range(1, self.epochs + 1):
            self.student.train()
            total_kd, total_ce, total_loss_sum = 0.0, 0.0, 0.0
            n = 0

            for images, labels in train_loader:
                self.optimizer.zero_grad()
                with torch.no_grad():
                    teacher_logits = self.teacher(images)
                student_logits = self.student(images)
                loss, components = self.kd_loss(student_logits, teacher_logits, labels)
                loss.backward()
                self.optimizer.step()

                batch_n = len(images)
                total_kd += components["kd_loss"] * batch_n
                total_ce += components["ce_loss"] * batch_n
                total_loss_sum += components["total"] * batch_n
                n += batch_n

            # Validation accuracy
            self.student.eval()
            correct, val_total = 0, 0
            with torch.no_grad():
                for images, labels in val_loader:
                    preds = self.student(images).argmax(1)
                    correct += (preds == labels).sum().item()
                    val_total += len(labels)

            ep = {
                "epoch": epoch,
                "kd_loss": total_kd / n,
                "ce_loss": total_ce / n,
                "total_loss": total_loss_sum / n,
                "val_acc": correct / val_total,
            }
            epoch_results.append(ep)

            if self.db is not None:
                for name in ["kd_loss", "ce_loss", "total_loss", "val_acc"]:
                    self.db.add(Metric(run_id=run_id, name=name, value=ep[name], step=epoch))
                self.db.commit()

        # Save student checkpoint
        checkpoint_dir = settings.artifacts_dir / "checkpoints"
        checkpoint_dir.mkdir(parents=True, exist_ok=True)
        path = checkpoint_dir / f"{run_id}.pt"
        torch.save({
            "model_type": "student",
            "distilled": True,
            "model_state_dict": self.student.state_dict(),
        }, path)

        if self.db is not None:
            run = self.db.get(Run, run_id)
            run.status = "done"
            run.finished_at = datetime.utcnow()
            self.db.commit()

        return DistillResult(run_id=run_id, epochs=epoch_results, checkpoint_path=path)
