"""
Thread-safe Faiss index manager with hot-swap support.

The index is loaded once at startup. A background watcher thread polls the
index file for updates (mtime change) and atomically swaps in the new index,
giving zero-downtime refresh when build_index.py writes a new version.

Usage:
    mgr = IndexManager("artifacts/two_tower/item_index.faiss",
                        "artifacts/two_tower/item_ids.npy")
    scores, item_ids = mgr.search(user_emb, k=100)
"""
from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Tuple

import numpy as np
import faiss

logger = logging.getLogger(__name__)


class IndexManager:
    def __init__(
        self,
        index_path: str,
        ids_path: str,
        poll_interval_s: int = 60,
    ):
        self._index_path    = Path(index_path)
        self._ids_path      = Path(ids_path)
        self._poll_interval = poll_interval_s

        self._lock:      threading.RLock   = threading.RLock()
        self._index:     faiss.Index | None = None
        self._item_ids:  np.ndarray | None  = None
        self._last_mtime: float             = 0.0

        self._load()
        self._start_watcher()

    # ── Internal ────────────────────────────────────────────────────────────

    def _load(self) -> None:
        index    = faiss.read_index(str(self._index_path))
        ids      = np.load(str(self._ids_path))
        mtime    = self._index_path.stat().st_mtime
        with self._lock:
            self._index      = index
            self._item_ids   = ids
            self._last_mtime = mtime
        logger.info(
            "Faiss index loaded: %d items (mtime=%.0f)", index.ntotal, mtime
        )

    def _start_watcher(self) -> None:
        def _watch():
            while True:
                time.sleep(self._poll_interval)
                try:
                    mtime = self._index_path.stat().st_mtime
                    if mtime > self._last_mtime:
                        logger.info("Index file updated — hot-swapping")
                        self._load()
                except Exception as exc:
                    logger.warning("Index watcher error: %s", exc)

        threading.Thread(target=_watch, daemon=True, name="index-watcher").start()

    # ── Public API ──────────────────────────────────────────────────────────

    def search(self, query: np.ndarray, k: int) -> Tuple[np.ndarray, np.ndarray]:
        """
        query : (1, D) float32, L2-normalised
        Returns (scores, item_ids) each shape (k,)
        """
        with self._lock:
            D, I   = self._index.search(query, k)
            ids    = self._item_ids[I[0]]
        return D[0], ids

    @property
    def ntotal(self) -> int:
        with self._lock:
            return self._index.ntotal if self._index else 0
