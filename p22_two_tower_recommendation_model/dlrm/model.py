"""
DLRM (Deep Learning Recommendation Model) — Meta AI 2019.
Paper: https://arxiv.org/abs/1906.00091

Architecture:
  Sparse features  → per-feature embeddings
  Dense features   → Bottom MLP → dense embedding
  Interaction layer: all pairwise dot products of [dense_emb, sparse_embs]
  Top MLP          → sigmoid → click probability

Features used:
  Sparse  : user_id, item_id, category, brand_id, age_bucket, gender, country, price_bucket
  Dense   : none (all features are categorical in this dataset)
            (the Bottom MLP receives a learned "dense placeholder" of dim 1 → emb_dim)
"""

import torch
import torch.nn as nn
import torch.nn.functional as F
from dataclasses import dataclass, field
from typing import List


@dataclass
class DLRMConfig:
    # Vocabulary sizes per sparse feature
    n_users: int        = 5_001
    n_items: int        = 10_001
    n_categories: int   = 20
    n_brands: int       = 100
    n_age_buckets: int  = 7
    n_genders: int      = 2
    n_countries: int    = 50
    n_price_buckets: int = 5

    # Architecture
    emb_dim: int        = 16    # embedding dim for ALL sparse features (must match bottom MLP output)
    bottom_mlp: List[int] = field(default_factory=lambda: [64, 16])
    top_mlp: List[int]    = field(default_factory=lambda: [128, 64, 32])
    dropout: float      = 0.1

    # Dense input dim (0 if no continuous features)
    n_dense_features: int = 1   # we feed a bias-like scalar=1 as placeholder

    @property
    def n_sparse_features(self) -> int:
        return 8  # user_id, item_id, category, brand_id, age_bucket, gender, country, price_bucket

    @property
    def interaction_out_dim(self) -> int:
        # Dot products of all pairs from (n_sparse + 1 dense) embeddings
        # = n*(n-1)/2 where n = n_sparse + 1
        n = self.n_sparse_features + 1
        return n * (n - 1) // 2


def _mlp(in_dim: int, hidden: List[int], out_dim: int, dropout: float,
         last_activation: bool = True) -> nn.Sequential:
    layers = []
    prev = in_dim
    for h in hidden:
        layers += [nn.Linear(prev, h), nn.ReLU(), nn.Dropout(dropout)]
        prev = h
    layers.append(nn.Linear(prev, out_dim))
    if last_activation:
        layers.append(nn.ReLU())
    return nn.Sequential(*layers)


class DLRM(nn.Module):
    def __init__(self, cfg: DLRMConfig):
        super().__init__()
        self.cfg = cfg

        # ── Sparse embeddings ─────────────────────────────────────────────
        self.user_emb    = nn.Embedding(cfg.n_users,         cfg.emb_dim, padding_idx=0)
        self.item_emb    = nn.Embedding(cfg.n_items,         cfg.emb_dim, padding_idx=0)
        self.cat_emb     = nn.Embedding(cfg.n_categories,    cfg.emb_dim)
        self.brand_emb   = nn.Embedding(cfg.n_brands,        cfg.emb_dim)
        self.age_emb     = nn.Embedding(cfg.n_age_buckets,   cfg.emb_dim)
        self.gender_emb  = nn.Embedding(cfg.n_genders,       cfg.emb_dim)
        self.country_emb = nn.Embedding(cfg.n_countries,     cfg.emb_dim)
        self.price_emb   = nn.Embedding(cfg.n_price_buckets, cfg.emb_dim)

        # ── Bottom MLP (processes dense features → dense embedding) ───────
        self.bottom_mlp = _mlp(
            cfg.n_dense_features, cfg.bottom_mlp, cfg.emb_dim,
            cfg.dropout, last_activation=True
        )

        # ── Top MLP (processes concatenated interaction output) ────────────
        # Input = interaction_out_dim (pairwise dots) + emb_dim (dense passthrough)
        top_in = cfg.interaction_out_dim + cfg.emb_dim
        self.top_mlp = _mlp(
            top_in, cfg.top_mlp, 1, cfg.dropout, last_activation=False
        )

        self._init_weights()

    def _init_weights(self):
        for emb in [self.user_emb, self.item_emb, self.cat_emb,
                    self.brand_emb, self.age_emb, self.gender_emb,
                    self.country_emb, self.price_emb]:
            nn.init.normal_(emb.weight, mean=0, std=0.01)

    def _pairwise_dot_interactions(self, emb_list: List[torch.Tensor]) -> torch.Tensor:
        """
        Compute upper-triangle pairwise dot products.
        emb_list: list of (B, D) tensors, length = n
        Returns: (B, n*(n-1)//2)
        """
        T = torch.stack(emb_list, dim=1)   # (B, n, D)
        # Gram matrix
        gram = torch.bmm(T, T.transpose(1, 2))   # (B, n, n)
        # Upper triangle indices (excluding diagonal)
        n = len(emb_list)
        idx = torch.triu_indices(n, n, offset=1)
        dots = gram[:, idx[0], idx[1]]            # (B, n*(n-1)//2)
        return dots

    def forward(self, batch: dict) -> torch.Tensor:
        # ── Dense bottom MLP ──────────────────────────────────────────────
        # Use a constant dense input (scalar 1) as placeholder
        B = batch["user_id"].size(0)
        dense_input = torch.ones(B, self.cfg.n_dense_features,
                                 device=batch["user_id"].device)
        dense_emb = self.bottom_mlp(dense_input)   # (B, emb_dim)

        # ── Sparse embeddings ─────────────────────────────────────────────
        sparse_embs = [
            self.user_emb(batch["user_id"]),
            self.item_emb(batch["item_id"]),
            self.cat_emb(batch["category"]),
            self.brand_emb(batch["brand_id"]),
            self.age_emb(batch["age_bucket"]),
            self.gender_emb(batch["gender"]),
            self.country_emb(batch["country"]),
            self.price_emb(batch["price_bucket"]),
        ]

        # ── Feature interaction ───────────────────────────────────────────
        all_embs = [dense_emb] + sparse_embs
        interactions = self._pairwise_dot_interactions(all_embs)   # (B, C)

        # Concatenate interaction features + dense embedding
        x = torch.cat([interactions, dense_emb], dim=-1)

        # ── Top MLP → logit ───────────────────────────────────────────────
        logit = self.top_mlp(x).squeeze(-1)   # (B,)
        return logit

    @torch.no_grad()
    def predict_proba(self, batch: dict) -> torch.Tensor:
        return torch.sigmoid(self.forward(batch))
