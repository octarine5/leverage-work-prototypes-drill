from dataclasses import dataclass, asdict
from typing import Dict, Tuple

import torch
from torch.utils.data import DataLoader


@dataclass
class DatasetProfile:
    num_samples: int
    class_counts: Dict[int, int]
    class_balance_gini: float  # 0=perfectly balanced, 1=all one class
    pixel_mean: float
    pixel_std: float
    sample_shape: Tuple[int, ...]

    def to_dict(self) -> dict:
        d = asdict(self)
        d["sample_shape"] = list(self.sample_shape)
        return d


def _gini_impurity(counts: Dict[int, int]) -> float:
    total = sum(counts.values())
    if total == 0:
        return 0.0
    probs = [c / total for c in counts.values()]
    return 1.0 - sum(p * p for p in probs)


def profile_dataset(loader: DataLoader, max_batches: int = 20) -> DatasetProfile:
    """Compute statistics over a DataLoader (up to max_batches)."""
    class_counts: Dict[int, int] = {}
    pixel_sum = 0.0
    pixel_sq_sum = 0.0
    total_pixels = 0
    sample_shape: Tuple[int, ...] = ()
    num_samples = 0

    for i, (images, labels) in enumerate(loader):
        if i >= max_batches:
            break
        if not sample_shape:
            sample_shape = tuple(images.shape[1:])

        for label in labels.tolist():
            class_counts[label] = class_counts.get(label, 0) + 1

        n_pixels = images[0].numel()
        pixel_sum += images.sum().item()
        pixel_sq_sum += (images ** 2).sum().item()
        total_pixels += images.numel()
        num_samples += len(images)

    mean = pixel_sum / total_pixels if total_pixels > 0 else 0.0
    std = ((pixel_sq_sum / total_pixels) - mean ** 2) ** 0.5 if total_pixels > 0 else 0.0

    return DatasetProfile(
        num_samples=num_samples,
        class_counts=dict(sorted(class_counts.items())),
        class_balance_gini=_gini_impurity(class_counts),
        pixel_mean=round(mean, 6),
        pixel_std=round(std, 6),
        sample_shape=sample_shape,
    )
