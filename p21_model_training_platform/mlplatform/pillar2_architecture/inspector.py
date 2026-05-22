from typing import Any

import torch
import torch.nn as nn
from torch.utils.data import DataLoader

from mlplatform.pillar2_architecture.weight_distributor import WeightDistributor, WeightStats


def get_weight_stats(model: nn.Module) -> list[WeightStats]:
    return WeightDistributor().get_weight_stats(model)


def count_parameters(model: nn.Module) -> dict[str, int]:
    total = sum(p.numel() for p in model.parameters())
    trainable = sum(p.numel() for p in model.parameters() if p.requires_grad)
    return {"total": total, "trainable": trainable, "frozen": total - trainable}


def get_activation_histogram(
    model: nn.Module,
    loader: DataLoader,
    n_batches: int = 5,
    n_buckets: int = 10,
) -> dict[str, list[float]]:
    """
    Hook-based activation collection for conv/linear layers.
    Returns {layer_name -> histogram bucket values (normalized)}.
    """
    activations: dict[str, list[float]] = {}
    hooks = []

    def make_hook(name: str):
        def hook(module, input, output):
            flat = output.detach().float().view(-1).tolist()
            activations.setdefault(name, []).extend(flat)
        return hook

    for name, module in model.named_modules():
        if isinstance(module, (nn.Conv2d, nn.Linear)):
            hooks.append(module.register_forward_hook(make_hook(name)))

    model.eval()
    with torch.no_grad():
        for i, (images, _) in enumerate(loader):
            if i >= n_batches:
                break
            model(images)

    for h in hooks:
        h.remove()

    histograms = {}
    for name, values in activations.items():
        t = torch.tensor(values)
        counts = torch.histc(t, bins=n_buckets, min=float(t.min()), max=float(t.max()))
        histograms[name] = (counts / counts.sum()).tolist()

    return histograms
