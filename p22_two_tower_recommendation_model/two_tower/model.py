"""
Two-Tower (Dual Encoder) recommendation model.

Architecture:
  User Tower  : [user_id_emb | age_emb | gender_emb | country_emb] → MLP → L2-norm
  Item Tower  : [item_id_emb | category_emb | brand_emb | price_emb] → MLP → L2-norm
  Score       : dot_product(user_emb, item_emb)
  Loss        : in-batch softmax with temperature (contrastive)
"""

import torch
import torch.nn as nn
import torch.nn.functional as F
from dataclasses import dataclass


@dataclass
class TwoTowerConfig:
    # Vocabulary sizes
    n_users: int = 5_001
    n_items: int = 10_001
    n_age_buckets: int = 7
    n_genders: int = 2
    n_countries: int = 50
    n_categories: int = 20
    n_brands: int = 100
    n_price_buckets: int = 5
    # Architecture
    id_emb_dim: int = 32        # embedding dim for ID fields
    feat_emb_dim: int = 16      # embedding dim for categorical side features
    tower_hidden: list = None   # MLP hidden sizes inside each tower
    output_dim: int = 64        # final embedding dim (shared between towers)
    dropout: float = 0.1
    temperature: float = 0.05   # softmax temperature for in-batch loss

    def __post_init__(self):
        if self.tower_hidden is None:
            self.tower_hidden = [256, 128]


def _mlp(in_dim: int, hidden_sizes: list, out_dim: int, dropout: float) -> nn.Sequential:
    layers = []
    prev = in_dim
    for h in hidden_sizes:
        layers += [nn.Linear(prev, h), nn.ReLU(), nn.Dropout(dropout)]
        prev = h
    layers.append(nn.Linear(prev, out_dim))
    return nn.Sequential(*layers)


class UserTower(nn.Module):
    def __init__(self, cfg: TwoTowerConfig):
        super().__init__()
        self.user_emb     = nn.Embedding(cfg.n_users,       cfg.id_emb_dim,   padding_idx=0)
        self.age_emb      = nn.Embedding(cfg.n_age_buckets, cfg.feat_emb_dim)
        self.gender_emb   = nn.Embedding(cfg.n_genders,     cfg.feat_emb_dim)
        self.country_emb  = nn.Embedding(cfg.n_countries,   cfg.feat_emb_dim)

        in_dim = cfg.id_emb_dim + 3 * cfg.feat_emb_dim
        self.mlp = _mlp(in_dim, cfg.tower_hidden, cfg.output_dim, cfg.dropout)

    def forward(self, user_id, age_bucket, gender, country):
        x = torch.cat(
            [
                self.user_emb(user_id),
                self.age_emb(age_bucket),
                self.gender_emb(gender),
                self.country_emb(country),
            ],
            dim=-1,
        )
        return F.normalize(self.mlp(x), dim=-1)   # L2-normalize for dot-product = cosine


class ItemTower(nn.Module):
    def __init__(self, cfg: TwoTowerConfig):
        super().__init__()
        self.item_emb   = nn.Embedding(cfg.n_items,        cfg.id_emb_dim,   padding_idx=0)
        self.cat_emb    = nn.Embedding(cfg.n_categories,   cfg.feat_emb_dim)
        self.brand_emb  = nn.Embedding(cfg.n_brands,       cfg.feat_emb_dim)
        self.price_emb  = nn.Embedding(cfg.n_price_buckets, cfg.feat_emb_dim)

        in_dim = cfg.id_emb_dim + 3 * cfg.feat_emb_dim
        self.mlp = _mlp(in_dim, cfg.tower_hidden, cfg.output_dim, cfg.dropout)

    def forward(self, item_id, category, brand_id, price_bucket):
        x = torch.cat(
            [
                self.item_emb(item_id),
                self.cat_emb(category),
                self.brand_emb(brand_id),
                self.price_emb(price_bucket),
            ],
            dim=-1,
        )
        return F.normalize(self.mlp(x), dim=-1)


class TwoTowerModel(nn.Module):
    """
    Full model used during training.
    At inference time, use UserTower and ItemTower separately.
    """

    def __init__(self, cfg: TwoTowerConfig):
        super().__init__()
        self.cfg = cfg
        self.user_tower = UserTower(cfg)
        self.item_tower = ItemTower(cfg)
        self.temperature = cfg.temperature

    def forward(self, batch: dict) -> dict:
        user_emb = self.user_tower(
            batch["user_id"],
            batch["age_bucket"],
            batch["gender"],
            batch["country"],
        )
        item_emb = self.item_tower(
            batch["item_id"],
            batch["category"],
            batch["brand_id"],
            batch["price_bucket"],
        )
        return {"user_emb": user_emb, "item_emb": item_emb}

    def in_batch_loss(self, user_emb: torch.Tensor, item_emb: torch.Tensor) -> torch.Tensor:
        """
        In-batch softmax loss.
        For each user, treat the paired item as positive and all other
        items in the batch as negatives.
        logits: (B, B) — row i, col j = similarity(user_i, item_j)
        target: diagonal (i, i) = positive pair
        """
        logits = torch.matmul(user_emb, item_emb.T) / self.temperature  # (B, B)
        labels = torch.arange(logits.size(0), device=logits.device)
        # Symmetric loss: both user→item and item→user
        loss = (
            F.cross_entropy(logits, labels) +
            F.cross_entropy(logits.T, labels)
        ) / 2
        return loss

    @torch.no_grad()
    def score(self, user_batch: dict, item_batch: dict) -> torch.Tensor:
        """Point-wise scoring for evaluation (returns similarity scalar per pair)."""
        u = self.user_tower(**user_batch)
        v = self.item_tower(**item_batch)
        return (u * v).sum(dim=-1)   # dot product (= cosine since L2-normed)
