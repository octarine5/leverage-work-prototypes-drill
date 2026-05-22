"""
Fallback ranker — used when Triton is unavailable.

Loads pre-computed item embeddings from disk and ranks candidates via
numpy dot product (no GPU, no Triton RPC required).

Cold-start proxy: when a user embedding cannot be computed (e.g. first
request before Triton warms up), the mean item embedding is used as a
popularity prior.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Tuple, List

import numpy as np
import faiss

logger = logging.getLogger(__name__)

ARTIFACT_DIR = Path(os.environ.get("ARTIFACT_DIR", "artifacts/two_tower"))


class FallbackRanker:
    def __init__(self):
        self._item_embs:     np.ndarray | None = None
        self._item_ids:      np.ndarray | None = None
        self._mean_item_emb: np.ndarray | None = None
        self._load()

    def _load(self) -> None:
        emb_path = ARTIFACT_DIR / "item_embeddings.npy"
        ids_path = ARTIFACT_DIR / "item_ids.npy"
        if not emb_path.exists() or not ids_path.exists():
            logger.warning("Fallback ranker: missing embeddings; will return empty results")
            return
        embs = np.load(emb_path).astype(np.float32)
        faiss.normalize_L2(embs)
        self._item_embs     = embs
        self._item_ids      = np.load(ids_path)
        self._mean_item_emb = embs.mean(axis=0, keepdims=True)
        faiss.normalize_L2(self._mean_item_emb)
        logger.info("Fallback ranker: loaded %d item embeddings", len(self._item_ids))

    def rank(
        self, user_emb: np.ndarray, k: int
    ) -> Tuple[List[int], List[float]]:
        """
        user_emb : (1, D) float32, L2-normalised
        Returns  : (item_ids, scores)
        """
        if self._item_embs is None:
            return [], []
        scores  = (self._item_embs @ user_emb.T).squeeze()   # (N,)
        top_k   = min(k, len(scores))
        idx     = np.argpartition(scores, -top_k)[-top_k:]
        idx     = idx[np.argsort(-scores[idx])]
        return self._item_ids[idx].tolist(), scores[idx].tolist()

    def cold_start_rank(self, k: int) -> Tuple[List[int], List[float]]:
        """Return popular items when user embedding is unavailable."""
        if self._mean_item_emb is None:
            return [], []
        return self.rank(self._mean_item_emb, k)

    @property
    def available(self) -> bool:
        return self._item_embs is not None
