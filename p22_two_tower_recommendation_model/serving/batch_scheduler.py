"""
PID-based adaptive batch scheduler.

Maintains a target p95 latency SLO by adjusting the inference batch size
in real time using a PID controller.

  error     = target_latency_ms − p95(measured)
  Δbatch    = Kp·error + Ki·∫error + Kd·Δerror

Usage:
    sched = BatchScheduler(target_latency_ms=50.0)
    batch_size = sched.get_batch_size()   # use as max items per Triton call
    ...
    sched.record(latency_ms=42.1)         # feed back measured latency
"""
from __future__ import annotations

import collections
import logging
import threading
import time

logger = logging.getLogger(__name__)


class BatchScheduler:
    def __init__(
        self,
        target_latency_ms: float = 50.0,
        min_batch: int = 1,
        max_batch: int = 512,
        Kp: float = 0.5,
        Ki: float = 0.05,
        Kd: float = 0.1,
        window: int = 50,
        update_interval_s: float = 5.0,
    ):
        self.target            = target_latency_ms
        self.min_batch         = min_batch
        self.max_batch         = max_batch
        self.Kp, self.Ki, self.Kd = Kp, Ki, Kd
        self.window            = window
        self.update_interval   = update_interval_s

        self._batch_size:  float = float(min_batch)
        self._latencies:   collections.deque = collections.deque(maxlen=window)
        self._integral:    float = 0.0
        self._prev_error:  float = 0.0
        self._lock:        threading.Lock = threading.Lock()
        self._last_update: float = time.monotonic()

    # ── Public API ──────────────────────────────────────────────────────────

    def record(self, latency_ms: float) -> None:
        """Call after each inference with the measured latency."""
        with self._lock:
            self._latencies.append(latency_ms)
            now = time.monotonic()
            if (
                now - self._last_update >= self.update_interval
                and len(self._latencies) >= 10
            ):
                self._update()
                self._last_update = now

    def get_batch_size(self) -> int:
        with self._lock:
            return max(self.min_batch, int(self._batch_size))

    # ── Internal ────────────────────────────────────────────────────────────

    def _update(self) -> None:
        sorted_lats = sorted(self._latencies)
        p95         = sorted_lats[int(0.95 * len(sorted_lats))]
        error       = self.target - p95

        self._integral  += error
        derivative       = error - self._prev_error
        self._prev_error = error

        delta            = self.Kp * error + self.Ki * self._integral + self.Kd * derivative
        new_batch        = self._batch_size + delta
        self._batch_size = float(
            max(self.min_batch, min(self.max_batch, new_batch))
        )
        logger.debug(
            "PID: p95=%.1fms target=%.1fms Δ=%.2f → batch=%d",
            p95, self.target, delta, int(self._batch_size),
        )
