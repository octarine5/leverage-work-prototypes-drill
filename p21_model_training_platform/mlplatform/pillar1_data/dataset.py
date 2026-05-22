from pathlib import Path
from typing import Optional

import torch
from torch.utils.data import DataLoader, Dataset, random_split, Subset
from torchvision.datasets import MNIST

from mlplatform.pillar1_data.transforms import get_transform


def get_mnist_loaders(
    data_dir: Path,
    batch_size: int = 64,
    val_split: float = 0.1,
    transform_preset: str = "train",
    num_workers: int = 0,
) -> tuple[DataLoader, DataLoader, DataLoader]:
    """Download MNIST and return (train_loader, val_loader, test_loader)."""
    train_transform = get_transform(transform_preset)
    eval_transform = get_transform("eval")

    full_train = MNIST(root=str(data_dir), train=True, download=True, transform=train_transform)
    test_set = MNIST(root=str(data_dir), train=False, download=True, transform=eval_transform)

    n_val = int(len(full_train) * val_split)
    n_train = len(full_train) - n_val
    train_set, val_set = random_split(
        full_train, [n_train, n_val], generator=torch.Generator().manual_seed(42)
    )

    train_loader = DataLoader(train_set, batch_size=batch_size, shuffle=True, num_workers=num_workers)
    val_loader = DataLoader(val_set, batch_size=batch_size, shuffle=False, num_workers=num_workers)
    test_loader = DataLoader(test_set, batch_size=batch_size, shuffle=False, num_workers=num_workers)

    return train_loader, val_loader, test_loader


class MNISTSubset(Dataset):
    """Wraps MNIST and filters to specific digit classes for fine-tuning demos."""

    def __init__(self, base_dataset: MNIST, classes: Optional[list[int]] = None):
        self.base = base_dataset
        if classes is not None:
            targets = base_dataset.targets
            mask = torch.zeros(len(targets), dtype=torch.bool)
            for c in classes:
                mask |= targets == c
            self.indices = mask.nonzero(as_tuple=True)[0].tolist()
        else:
            self.indices = list(range(len(base_dataset)))

    def __len__(self) -> int:
        return len(self.indices)

    def __getitem__(self, idx: int):
        return self.base[self.indices[idx]]


def get_subset_loaders(
    data_dir: Path,
    classes: list[int],
    batch_size: int = 64,
    val_split: float = 0.1,
) -> tuple[DataLoader, DataLoader]:
    """Loaders for a class-filtered subset (used in LoRA fine-tuning demo)."""
    transform = get_transform("eval")
    full_train = MNIST(root=str(data_dir), train=True, download=True, transform=transform)
    full_test = MNIST(root=str(data_dir), train=False, download=True, transform=transform)

    train_sub = MNISTSubset(full_train, classes)
    test_sub = MNISTSubset(full_test, classes)

    n_val = max(1, int(len(train_sub) * val_split))
    n_train = len(train_sub) - n_val
    train_split, val_split_set = random_split(
        train_sub, [n_train, n_val], generator=torch.Generator().manual_seed(42)
    )

    return (
        DataLoader(train_split, batch_size=batch_size, shuffle=True),
        DataLoader(val_split_set, batch_size=batch_size, shuffle=False),
    )
