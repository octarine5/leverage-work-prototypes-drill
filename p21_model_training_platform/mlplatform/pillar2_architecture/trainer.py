import copy
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Literal

import torch
import torch.nn as nn
from torch import Tensor
from torch.utils.data import DataLoader

from mlplatform.config import settings
from mlplatform.models_db import Run, Metric


class TrainResult:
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


class BaseTrainer:
    def __init__(
        self,
        model: nn.Module,
        epochs: int,
        lr: float,
        db,
        model_type: str,
    ):
        self.model = model
        self.epochs = epochs
        self.lr = lr
        self.db = db
        self.model_type = model_type
        self.optimizer = torch.optim.Adam(model.parameters(), lr=lr)
        self.criterion = nn.CrossEntropyLoss()

    def _log_metric(self, run_id: str, name: str, value: float, step: int) -> None:
        if self.db is not None:
            self.db.add(Metric(run_id=run_id, name=name, value=value, step=step))
            self.db.commit()

    def _train_epoch(self, loader: DataLoader) -> dict[str, float]:
        self.model.train()
        total_loss, correct, total = 0.0, 0, 0
        for images, labels in loader:
            self.optimizer.zero_grad()
            outputs = self.model(images)
            loss = self.criterion(outputs, labels)
            loss.backward()
            self.optimizer.step()
            total_loss += loss.item() * len(images)
            correct += (outputs.argmax(1) == labels).sum().item()
            total += len(images)
        return {"train_loss": total_loss / total, "train_acc": correct / total}

    def _evaluate(self, loader: DataLoader) -> dict[str, float]:
        self.model.eval()
        total_loss, correct, total = 0.0, 0, 0
        with torch.no_grad():
            for images, labels in loader:
                outputs = self.model(images)
                loss = self.criterion(outputs, labels)
                total_loss += loss.item() * len(images)
                correct += (outputs.argmax(1) == labels).sum().item()
                total += len(images)
        return {"val_loss": total_loss / total, "val_acc": correct / total}

    def _save_checkpoint(self, run_id: str) -> Path:
        checkpoint_dir = settings.artifacts_dir / "checkpoints"
        checkpoint_dir.mkdir(parents=True, exist_ok=True)
        path = checkpoint_dir / f"{run_id}.pt"
        torch.save({
            "model_type": self.model_type,
            "model_state_dict": self.model.state_dict(),
            "optimizer_state_dict": self.optimizer.state_dict(),
        }, path)
        return path


class SingleTrainer(BaseTrainer):
    """Standard single-device training."""

    def train(self, train_loader: DataLoader, val_loader: DataLoader) -> TrainResult:
        run_id = str(uuid.uuid4())
        if self.db is not None:
            run = Run(
                id=run_id,
                status="running",
                config={"model_type": self.model_type, "epochs": self.epochs, "lr": self.lr},
            )
            self.db.add(run)
            self.db.commit()

        epoch_results = []
        for epoch in range(1, self.epochs + 1):
            train_metrics = self._train_epoch(train_loader)
            val_metrics = self._evaluate(val_loader)
            metrics = {**train_metrics, **val_metrics, "epoch": epoch}
            epoch_results.append(metrics)

            step = epoch
            self._log_metric(run_id, "train_loss", train_metrics["train_loss"], step)
            self._log_metric(run_id, "train_acc", train_metrics["train_acc"], step)
            self._log_metric(run_id, "val_loss", val_metrics["val_loss"], step)
            self._log_metric(run_id, "val_acc", val_metrics["val_acc"], step)

        checkpoint_path = self._save_checkpoint(run_id)

        if self.db is not None:
            run = self.db.get(Run, run_id)
            run.status = "done"
            run.finished_at = datetime.utcnow()
            self.db.commit()

        return TrainResult(run_id=run_id, epochs=epoch_results, checkpoint_path=checkpoint_path)


class DataParallelSimTrainer(BaseTrainer):
    """
    Simulates distributed DataParallel on CPU using Python threads.
    Each 'shard' processes a portion of the batch; gradients are averaged
    back to the master model before the optimizer step.
    """

    def __init__(self, model: nn.Module, epochs: int, lr: float, db, model_type: str, num_shards: int = 2):
        super().__init__(model, epochs, lr, db, model_type)
        self.num_shards = num_shards

    def _shard_forward_backward(
        self,
        shard_model: nn.Module,
        shard_images: Tensor,
        shard_labels: Tensor,
        results: list,
        idx: int,
    ) -> None:
        shard_model.train()
        # Zero shard grads
        for p in shard_model.parameters():
            if p.grad is not None:
                p.grad.zero_()
        outputs = shard_model(shard_images)
        loss = self.criterion(outputs, shard_labels)
        loss.backward()
        correct = (outputs.argmax(1) == shard_labels).sum().item()
        results[idx] = {"loss": loss.item(), "correct": correct, "total": len(shard_labels)}

    def _average_gradients(self, shard_models: list[nn.Module]) -> None:
        """FedAvg-style gradient averaging into master model."""
        for master_param, *shard_params in zip(
            self.model.parameters(), *[m.parameters() for m in shard_models]
        ):
            grad_sum = torch.zeros_like(master_param.data)
            for sp in shard_params:
                if sp.grad is not None:
                    grad_sum += sp.grad
            master_param.grad = grad_sum / len(shard_models)

    def _train_epoch_distributed(self, loader: DataLoader) -> dict[str, float]:
        total_loss, correct, total = 0.0, 0, 0

        for images, labels in loader:
            # Step 1: Broadcast master weights to shards
            shard_models = [copy.deepcopy(self.model) for _ in range(self.num_shards)]

            # Step 2: Split batch across shards
            chunk_size = max(1, len(images) // self.num_shards)
            shard_results: list = [None] * self.num_shards
            threads = []
            for i, shard_model in enumerate(shard_models):
                start = i * chunk_size
                end = start + chunk_size if i < self.num_shards - 1 else len(images)
                t = threading.Thread(
                    target=self._shard_forward_backward,
                    args=(shard_model, images[start:end], labels[start:end], shard_results, i),
                )
                threads.append(t)
                t.start()
            for t in threads:
                t.join()

            # Step 3: Average gradients to master
            self.optimizer.zero_grad()
            self._average_gradients(shard_models)

            # Step 4: Master optimizer step
            self.optimizer.step()

            for r in shard_results:
                if r:
                    total_loss += r["loss"] * r["total"]
                    correct += r["correct"]
                    total += r["total"]

        return {"train_loss": total_loss / max(total, 1), "train_acc": correct / max(total, 1)}

    def train(self, train_loader: DataLoader, val_loader: DataLoader) -> TrainResult:
        run_id = str(uuid.uuid4())
        if self.db is not None:
            run = Run(
                id=run_id,
                status="running",
                config={
                    "model_type": self.model_type,
                    "epochs": self.epochs,
                    "lr": self.lr,
                    "num_shards": self.num_shards,
                    "distributed": True,
                },
            )
            self.db.add(run)
            self.db.commit()

        epoch_results = []
        for epoch in range(1, self.epochs + 1):
            train_metrics = self._train_epoch_distributed(train_loader)
            val_metrics = self._evaluate(val_loader)
            metrics = {**train_metrics, **val_metrics, "epoch": epoch}
            epoch_results.append(metrics)

            step = epoch
            self._log_metric(run_id, "train_loss", train_metrics["train_loss"], step)
            self._log_metric(run_id, "train_acc", train_metrics["train_acc"], step)
            self._log_metric(run_id, "val_loss", val_metrics["val_loss"], step)
            self._log_metric(run_id, "val_acc", val_metrics["val_acc"], step)

        checkpoint_path = self._save_checkpoint(run_id)

        if self.db is not None:
            run = self.db.get(Run, run_id)
            run.status = "done"
            run.finished_at = datetime.utcnow()
            self.db.commit()

        return TrainResult(run_id=run_id, epochs=epoch_results, checkpoint_path=checkpoint_path)
