import uuid
from datetime import datetime
from pathlib import Path
from typing import Optional

import torch
from torch.utils.data import DataLoader

from mlplatform.config import settings
from mlplatform.models_db import Run, Metric
from mlplatform.pillar2_architecture.student import StudentCNN
from mlplatform.pillar3_distillation.lora import inject_lora, merge_lora, get_lora_param_count


class FineTuneResult:
    def __init__(self, run_id: str, epochs: list[dict], lora_stats: dict, checkpoint_path: Path):
        self.run_id = run_id
        self.epochs = epochs
        self.lora_stats = lora_stats
        self.checkpoint_path = checkpoint_path

    def to_dict(self) -> dict:
        return {
            "run_id": self.run_id,
            "epochs": self.epochs,
            "lora_stats": self.lora_stats,
            "checkpoint_path": str(self.checkpoint_path),
        }


class FineTuner:
    """
    Fine-tunes a StudentCNN using LoRA adapters.

    1. Load student checkpoint
    2. inject_lora() on target_modules
    3. Freeze all non-LoRA parameters
    4. Train only LoRA params
    5. Optionally merge_lora() and save a clean checkpoint
    """

    def __init__(
        self,
        base_checkpoint: str,  # run_id of saved student
        target_modules: list[str] = None,
        rank: int = 4,
        alpha: float = 16.0,
        epochs: int = 2,
        lr: float = 5e-4,
        merge_after: bool = True,
        db=None,
    ):
        self.base_checkpoint = base_checkpoint
        self.target_modules = target_modules or ["fc1", "fc2"]
        self.rank = rank
        self.alpha = alpha
        self.epochs = epochs
        self.lr = lr
        self.merge_after = merge_after
        self.db = db

    def fine_tune(self, train_loader: DataLoader, val_loader: DataLoader) -> FineTuneResult:
        # Load base student
        checkpoint_path = settings.artifacts_dir / "checkpoints" / f"{self.base_checkpoint}.pt"
        ckpt = torch.load(checkpoint_path, map_location="cpu", weights_only=True)
        model = StudentCNN()
        model.load_state_dict(ckpt["model_state_dict"])

        # Inject LoRA
        model = inject_lora(model, self.target_modules, rank=self.rank, alpha=self.alpha)
        lora_stats = get_lora_param_count(model)

        # Only LoRA params in optimizer
        optimizer = torch.optim.Adam(
            [p for p in model.parameters() if p.requires_grad], lr=self.lr
        )
        criterion = torch.nn.CrossEntropyLoss()

        run_id = str(uuid.uuid4())
        if self.db is not None:
            run = Run(
                id=run_id,
                status="running",
                config={
                    "type": "lora_finetune",
                    "base_run": self.base_checkpoint,
                    "target_modules": self.target_modules,
                    "rank": self.rank,
                    "alpha": self.alpha,
                    "epochs": self.epochs,
                    "lora_trainable_pct": lora_stats["trainable_ratio_pct"],
                },
            )
            self.db.add(run)
            self.db.commit()

        epoch_results = []
        for epoch in range(1, self.epochs + 1):
            model.train()
            total_loss, n = 0.0, 0
            for images, labels in train_loader:
                optimizer.zero_grad()
                outputs = model(images)
                loss = criterion(outputs, labels)
                loss.backward()
                optimizer.step()
                total_loss += loss.item() * len(images)
                n += len(images)

            model.eval()
            correct, val_total = 0, 0
            with torch.no_grad():
                for images, labels in val_loader:
                    preds = model(images).argmax(1)
                    correct += (preds == labels).sum().item()
                    val_total += len(labels)

            ep = {
                "epoch": epoch,
                "train_loss": total_loss / n,
                "val_acc": correct / val_total,
            }
            epoch_results.append(ep)

            if self.db is not None:
                for name in ["train_loss", "val_acc"]:
                    self.db.add(Metric(run_id=run_id, name=name, value=ep[name], step=epoch))
                self.db.commit()

        # Optionally merge LoRA into base weights
        if self.merge_after:
            model = merge_lora(model)

        # Save checkpoint
        save_dir = settings.artifacts_dir / "checkpoints"
        save_dir.mkdir(parents=True, exist_ok=True)
        save_path = save_dir / f"{run_id}.pt"
        torch.save({
            "model_type": "student",
            "lora_finetuned": True,
            "merged": self.merge_after,
            "model_state_dict": model.state_dict(),
        }, save_path)

        if self.db is not None:
            run = self.db.get(Run, run_id)
            run.status = "done"
            run.finished_at = datetime.utcnow()
            self.db.commit()

        return FineTuneResult(
            run_id=run_id,
            epochs=epoch_results,
            lora_stats=lora_stats,
            checkpoint_path=save_path,
        )
