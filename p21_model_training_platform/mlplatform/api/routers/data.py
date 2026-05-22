import base64
import io
import random

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from mlplatform.api.deps import get_db
from mlplatform.config import settings
from mlplatform.pillar1_data.dataset import get_mnist_loaders
from mlplatform.pillar1_data.profiler import profile_dataset

router = APIRouter(prefix="/data", tags=["Pillar 1: Data"])


@router.post("/prepare")
def prepare_data(batch_size: int = 64, val_split: float = 0.1):
    """Download MNIST and split into train/val/test."""
    train_loader, val_loader, test_loader = get_mnist_loaders(
        data_dir=settings.mnist_data_dir,
        batch_size=batch_size,
        val_split=val_split,
    )
    return {
        "status": "ready",
        "train_batches": len(train_loader),
        "val_batches": len(val_loader),
        "test_batches": len(test_loader),
        "batch_size": batch_size,
    }


@router.get("/profile")
def profile_data(batch_size: int = 64):
    """Return dataset statistics for the current MNIST split."""
    if not settings.mnist_data_dir.exists():
        raise HTTPException(status_code=404, detail="Data not prepared. POST /data/prepare first.")
    train_loader, _, _ = get_mnist_loaders(
        data_dir=settings.mnist_data_dir,
        batch_size=batch_size,
    )
    profile = profile_dataset(train_loader)
    return profile.to_dict()


@router.get("/sample")
def sample_data(n: int = 8):
    """Return n random MNIST samples as base64 PNG."""
    from torchvision.datasets import MNIST
    from mlplatform.pillar1_data.transforms import get_transform
    import torch

    if not settings.mnist_data_dir.exists():
        raise HTTPException(status_code=404, detail="Data not prepared. POST /data/prepare first.")

    transform = get_transform("eval")
    dataset = MNIST(root=str(settings.mnist_data_dir), train=True, download=False, transform=transform)
    indices = random.sample(range(len(dataset)), min(n, len(dataset)))

    samples = []
    for idx in indices:
        image_tensor, label = dataset[idx]
        # De-normalize for display: reverse (x - 0.1307) / 0.3081
        img_raw = image_tensor * 0.3081 + 0.1307
        img_raw = (img_raw.squeeze().numpy() * 255).clip(0, 255).astype("uint8")
        from PIL import Image as PILImage
        pil_img = PILImage.fromarray(img_raw, mode="L")
        buf = io.BytesIO()
        pil_img.save(buf, format="PNG")
        encoded = base64.b64encode(buf.getvalue()).decode("utf-8")
        samples.append({"label": label, "image_b64": encoded})

    return {"samples": samples}


@router.get("/status")
def data_status():
    """Check whether MNIST data has been downloaded."""
    raw_dir = settings.mnist_data_dir / "MNIST" / "raw"
    ready = raw_dir.exists() and any(raw_dir.iterdir()) if raw_dir.exists() else False
    return {"ready": ready, "data_dir": str(settings.mnist_data_dir)}
