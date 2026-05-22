import copy
from dataclasses import dataclass, asdict

import torch
import torch.nn as nn


@dataclass
class WeightStats:
    layer: str
    shape: list[int]
    l2_norm: float
    mean: float
    std: float
    sparsity_pct: float  # % of weights near zero (|w| < 1e-3)

    def to_dict(self) -> dict:
        d = asdict(self)
        return d


class WeightDistributor:
    """
    Demonstrates three weight distribution strategies:

    1. broadcast_weights  — copy master weights to N shard models (AllBroadcast)
    2. average_weights    — FedAvg-style weight averaging across shards (AllReduce)
    3. shard_layers       — conceptual layer partitioning (educational visualization)
    """

    def broadcast_weights(self, master: nn.Module, shards: list[nn.Module]) -> None:
        """Copy master state dict to every shard (simulates parameter server broadcast)."""
        master_state = master.state_dict()
        for shard in shards:
            shard.load_state_dict(copy.deepcopy(master_state))

    def average_weights(self, shards: list[nn.Module], master: nn.Module) -> None:
        """Average shard weights into master (FedAvg / AllReduce simulation)."""
        if not shards:
            return
        avg_state = {}
        for key in shards[0].state_dict():
            stacked = torch.stack([s.state_dict()[key].float() for s in shards])
            avg_state[key] = stacked.mean(0)
        master.load_state_dict(avg_state)

    def shard_layers(self, model: nn.Module, num_shards: int) -> dict[str, list[str]]:
        """
        Conceptually partition model layers across shards (educational).
        Returns: {shard_id -> [layer_names]} — not actually executed split.
        """
        layer_names = [name for name, _ in model.named_parameters()]
        shards: dict[str, list[str]] = {f"shard_{i}": [] for i in range(num_shards)}
        for i, name in enumerate(layer_names):
            shard_id = f"shard_{i % num_shards}"
            shards[shard_id].append(name)
        return shards

    def get_weight_stats(self, model: nn.Module) -> list[WeightStats]:
        """Per-layer weight statistics for inspection."""
        stats = []
        for name, param in model.named_parameters():
            if param.requires_grad:
                data = param.data.float()
                sparsity = (data.abs() < 1e-3).float().mean().item()
                stats.append(WeightStats(
                    layer=name,
                    shape=list(param.shape),
                    l2_norm=round(data.norm(2).item(), 6),
                    mean=round(data.mean().item(), 6),
                    std=round(data.std().item(), 6),
                    sparsity_pct=round(sparsity * 100, 2),
                ))
        return stats
