import os
import tempfile
from pathlib import Path

import pytest
import torch
from torch.utils.data import DataLoader, TensorDataset

from mlplatform.config import settings


@pytest.fixture(autouse=True)
def temp_artifacts(tmp_path, monkeypatch):
    """Redirect all artifact writes to a temp dir."""
    monkeypatch.setattr(settings, "artifacts_dir", tmp_path)
    monkeypatch.setattr(settings, "mnist_data_dir", tmp_path / "data")
    monkeypatch.setattr(settings, "db_url", f"sqlite:///{tmp_path}/test.db")
    settings.ensure_dirs()
    yield tmp_path


@pytest.fixture
def tiny_loaders():
    """Return tiny train/val DataLoaders with synthetic MNIST-shaped data."""
    n_train, n_val = 64, 16
    images = torch.randn(n_train + n_val, 1, 28, 28)
    labels = torch.randint(0, 10, (n_train + n_val,))

    train_ds = TensorDataset(images[:n_train], labels[:n_train])
    val_ds = TensorDataset(images[n_train:], labels[n_train:])

    return (
        DataLoader(train_ds, batch_size=16, shuffle=False),
        DataLoader(val_ds, batch_size=16, shuffle=False),
    )


@pytest.fixture
def db_session(temp_artifacts):
    from mlplatform.database import init_db, SessionLocal
    init_db()
    db = SessionLocal()
    yield db
    db.close()


@pytest.fixture
def trained_student(tiny_loaders, db_session, temp_artifacts):
    """Train a tiny student model and return (run_id, checkpoint_path)."""
    from mlplatform.pillar2_architecture.student import StudentCNN
    from mlplatform.pillar2_architecture.trainer import SingleTrainer

    train_loader, val_loader = tiny_loaders
    model = StudentCNN()
    trainer = SingleTrainer(model=model, epochs=1, lr=1e-3, db=db_session, model_type="student")
    result = trainer.train(train_loader, val_loader)
    return result.run_id, result.checkpoint_path


@pytest.fixture
def trained_teacher(tiny_loaders, db_session, temp_artifacts):
    """Train a tiny teacher model and return (run_id, checkpoint_path)."""
    from mlplatform.pillar2_architecture.teacher import TeacherCNN
    from mlplatform.pillar2_architecture.trainer import SingleTrainer

    train_loader, val_loader = tiny_loaders
    model = TeacherCNN()
    trainer = SingleTrainer(model=model, epochs=1, lr=1e-3, db=db_session, model_type="teacher")
    result = trainer.train(train_loader, val_loader)
    return result.run_id, result.checkpoint_path
