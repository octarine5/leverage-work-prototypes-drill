import torch
from torch.utils.data import DataLoader, TensorDataset

from mlplatform.pillar1_data.profiler import profile_dataset, DatasetProfile
from mlplatform.pillar1_data.transforms import get_transform


def make_loader(n: int = 64) -> DataLoader:
    images = torch.randn(n, 1, 28, 28)
    labels = torch.randint(0, 10, (n,))
    return DataLoader(TensorDataset(images, labels), batch_size=16)


def test_profile_returns_correct_sample_count():
    loader = make_loader(64)
    profile = profile_dataset(loader)
    assert profile.num_samples == 64


def test_profile_class_counts_sum_to_samples():
    loader = make_loader(64)
    profile = profile_dataset(loader)
    assert sum(profile.class_counts.values()) == profile.num_samples


def test_profile_gini_in_range():
    loader = make_loader(128)
    profile = profile_dataset(loader)
    assert 0.0 <= profile.class_balance_gini <= 1.0


def test_profile_pixel_stats_are_finite():
    loader = make_loader(32)
    profile = profile_dataset(loader)
    assert profile.pixel_mean == profile.pixel_mean  # not NaN
    assert profile.pixel_std >= 0


def test_profile_to_dict():
    loader = make_loader(16)
    profile = profile_dataset(loader)
    d = profile.to_dict()
    assert "num_samples" in d
    assert "class_counts" in d
    assert isinstance(d["sample_shape"], list)


def test_transform_presets():
    for preset in ("train", "eval", "augmented"):
        t = get_transform(preset)
        img = torch.zeros(1, 28, 28)
        from PIL import Image
        import numpy as np
        pil = Image.fromarray((img.squeeze().numpy() * 255).astype("uint8"), mode="L")
        result = t(pil)
        assert result.shape == (1, 28, 28)
