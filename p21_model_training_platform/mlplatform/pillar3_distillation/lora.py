import math

import torch
import torch.nn as nn
from torch import Tensor


class LoRALayer(nn.Module):
    """
    Low-rank adapter wrapping an existing nn.Linear.

        W' = W + (B @ A) * (alpha / rank)

    A is initialized with small random values (Kaiming), B is zero-initialized.
    Only A and B are trained; the original W is frozen.
    """

    def __init__(self, original: nn.Linear, rank: int = 4, alpha: float = 16.0):
        super().__init__()
        self.original = original
        # Freeze original weights
        for p in self.original.parameters():
            p.requires_grad_(False)

        in_features = original.in_features
        out_features = original.out_features
        self.rank = rank
        self.scale = alpha / rank

        self.lora_A = nn.Parameter(torch.empty(rank, in_features))
        self.lora_B = nn.Parameter(torch.zeros(out_features, rank))
        nn.init.kaiming_uniform_(self.lora_A, a=math.sqrt(5))

    def forward(self, x: Tensor) -> Tensor:
        base = self.original(x)
        lora = (x @ self.lora_A.T @ self.lora_B.T) * self.scale
        return base + lora

    def merge(self) -> nn.Linear:
        """Absorb A@B into W and return a clean nn.Linear (removes LoRA)."""
        with torch.no_grad():
            merged_weight = self.original.weight + (self.lora_B @ self.lora_A) * self.scale
        new_linear = nn.Linear(
            self.original.in_features,
            self.original.out_features,
            bias=self.original.bias is not None,
        )
        new_linear.weight.data = merged_weight
        if self.original.bias is not None:
            new_linear.bias.data = self.original.bias.data.clone()
        return new_linear


def inject_lora(
    model: nn.Module,
    target_modules: list[str],
    rank: int = 4,
    alpha: float = 16.0,
) -> nn.Module:
    """
    Replace named Linear layers with LoRALayer wrappers in-place.
    Only target_modules are replaced; everything else stays frozen.
    """
    # Freeze all parameters first
    for p in model.parameters():
        p.requires_grad_(False)

    for name in target_modules:
        parts = name.split(".")
        parent = model
        for part in parts[:-1]:
            parent = getattr(parent, part)
        leaf_name = parts[-1]
        original_layer = getattr(parent, leaf_name)
        if isinstance(original_layer, nn.Linear):
            setattr(parent, leaf_name, LoRALayer(original_layer, rank=rank, alpha=alpha))

    return model


def merge_lora(model: nn.Module) -> nn.Module:
    """
    Replace all LoRALayer wrappers with clean merged nn.Linear layers.
    Returns the modified model (in-place).
    """
    for name, module in list(model.named_modules()):
        if isinstance(module, LoRALayer):
            parts = name.split(".")
            parent = model
            for part in parts[:-1]:
                parent = getattr(parent, part)
            setattr(parent, parts[-1], module.merge())

    # Unfreeze all after merging
    for p in model.parameters():
        p.requires_grad_(True)

    return model


def get_lora_param_count(model: nn.Module) -> dict[str, int]:
    """Returns base_params (frozen), lora_params (trainable), and ratio."""
    base = sum(p.numel() for p in model.parameters() if not p.requires_grad)
    lora = sum(p.numel() for p in model.parameters() if p.requires_grad)
    total = base + lora
    return {
        "base_params": base,
        "lora_params": lora,
        "total_params": total,
        "trainable_ratio_pct": round(lora / max(total, 1) * 100, 4),
    }
