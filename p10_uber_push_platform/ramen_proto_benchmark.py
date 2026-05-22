from __future__ import annotations

"""
Prototype: SSE-style unidirectional push with batched acks vs gRPC-style bidirectional stream with real-time acks.

This models the protocol behavior discussed in the prompt (not real SSE or gRPC on the wire).
Run: python3 ramen_proto_benchmark.py
"""

from collections import deque
from dataclasses import dataclass
import random
import statistics
import time


@dataclass(frozen=True)
class Msg:
    seq_id: int
    payload_bytes: int
    sent_ts: float


@dataclass
class Metrics:
    n_sent: int
    n_acked: int
    ack_lags_ms: list[float]
    inflight_bytes_samples: list[int]
    ack_calls: int  # baseline: periodic ack endpoint calls; improved: 0 "extra" calls (acks in-stream)

    def p(self, q: float) -> float:
        if not self.ack_lags_ms:
            return float("nan")
        xs = sorted(self.ack_lags_ms)
        i = int(q * (len(xs) - 1))
        return xs[i]

    def avg_inflight_bytes(self) -> float:
        return statistics.mean(self.inflight_bytes_samples) if self.inflight_bytes_samples else 0.0

    def max_inflight_bytes(self) -> int:
        return max(self.inflight_bytes_samples) if self.inflight_bytes_samples else 0


class BaselineSSELikeSession:
    """
    Models:
      - Server -> Client stream (unidirectional)
      - Client acks via separate /ramen/ack every ack_interval_s (batched)

    From prompt:
      - acks every 30s on separate endpoint
      - delivery state unknown up to 30s
    """

    def __init__(self, ack_interval_s: float):
        self.ack_interval_s = ack_interval_s
        self.server_inflight: dict[int, Msg] = {}  # inflight until ack arrives
        self.client_recv_buffer: deque[Msg] = deque()  # messages received, pending ack batch
        self.next_ack_ts = time.perf_counter() + ack_interval_s
        self.ack_calls = 0

    def server_send(self, m: Msg) -> None:
        self.server_inflight[m.seq_id] = m
        # deliver to client immediately in this in-process model
        self.client_recv_buffer.append(m)

    def client_tick_and_maybe_ack(self, now: float, metrics: Metrics) -> None:
        # batch ack every ack_interval_s (models /ramen/ack)
        if now >= self.next_ack_ts:
            self.ack_calls += 1
            while self.client_recv_buffer:
                m = self.client_recv_buffer.popleft()
                # ack arrives at server "now"
                if m.seq_id in self.server_inflight:
                    sent = self.server_inflight.pop(m.seq_id)
                    metrics.ack_lags_ms.append((now - sent.sent_ts) * 1000.0)
                    metrics.n_acked += 1
            self.next_ack_ts = now + self.ack_interval_s


class ImprovedGrpcLikeSession:
    """
    Models:
      - Server <-> Client bidirectional stream
      - Client acks immediately on the same stream

    From prompt:
      - bidirectional streaming enables instant acks without extra networking calls
    """

    def __init__(self):
        self.server_inflight: dict[int, Msg] = {}
        self.ack_calls = 0  # no separate ack endpoint calls

    def server_send(self, m: Msg, now: float, metrics: Metrics) -> None:
        self.server_inflight[m.seq_id] = m
        # deliver to client immediately, who immediately acks (same stream)
        self.client_on_message(m, now, metrics)

    def client_on_message(self, m: Msg, now: float, metrics: Metrics) -> None:
        # immediate ack
        if m.seq_id in self.server_inflight:
            sent = self.server_inflight.pop(m.seq_id)
            metrics.ack_lags_ms.append((now - sent.sent_ts) * 1000.0)
            metrics.n_acked += 1


def payload_bytes_distribution() -> int:
    """
    Mix of small + occasional large payloads.
    Fact from prompt: payloads can be >1MB; large payloads contribute to issues on slow networks.
    Assumption: exact distribution.
    """
    if random.random() < 0.02:
        return random.randint(1_100_000, 1_800_000)  # >1MB sometimes
    return random.randint(200, 4_000)


def run_benchmark(mode: str, duration_s: float, msg_rate_per_s: int, ack_interval_s: float) -> Metrics:
    start = time.perf_counter()
    now = start
    next_msg_ts = start
    seq = 0

    metrics = Metrics(
        n_sent=0,
        n_acked=0,
        ack_lags_ms=[],
        inflight_bytes_samples=[],
        ack_calls=0,
    )

    if mode == "baseline":
        sess = BaselineSSELikeSession(ack_interval_s=ack_interval_s)
    elif mode == "improved":
        sess = ImprovedGrpcLikeSession()
    else:
        raise ValueError("mode must be 'baseline' or 'improved'")

    # simple event loop
    while now - start < duration_s:
        now = time.perf_counter()

        # send messages at msg_rate_per_s
        while now >= next_msg_ts:
            seq += 1
            m = Msg(seq_id=seq, payload_bytes=payload_bytes_distribution(), sent_ts=now)
            metrics.n_sent += 1

            if mode == "baseline":
                sess.server_send(m)
            else:
                sess.server_send(m, now=now, metrics=metrics)

            next_msg_ts += 1.0 / msg_rate_per_s

        # baseline: maybe ack on interval
        if mode == "baseline":
            sess.client_tick_and_maybe_ack(now, metrics)

        # sample inflight bytes (memory footprint proxy)
        if mode == "baseline":
            inflight = sum(x.payload_bytes for x in sess.server_inflight.values())
            metrics.ack_calls = sess.ack_calls
        else:
            inflight = sum(x.payload_bytes for x in sess.server_inflight.values())
            metrics.ack_calls = sess.ack_calls

        metrics.inflight_bytes_samples.append(inflight)

        # tiny sleep to reduce busy-wait
        time.sleep(0.001)

    # flush final batch ack for baseline (end of run)
    if mode == "baseline":
        sess.client_tick_and_maybe_ack(time.perf_counter() + ack_interval_s, metrics)
        metrics.ack_calls = sess.ack_calls

    return metrics


def print_table(b: Metrics, g: Metrics) -> None:
    def row(name: str, base, imp):
        print(f"{name:<28} {str(base):>18} {str(imp):>18}")

    print("\n=== Benchmark Results (Illustrative) ===")
    print(f"{'Metric':<28} {'Baseline(SSE-like)':>18} {'Improved(gRPC-like)':>18}")
    print("-" * 70)
    row("sent", b.n_sent, g.n_sent)
    row("acked", b.n_acked, g.n_acked)
    row("ack_calls", b.ack_calls, g.ack_calls)
    row("p50_ack_lag_ms", round(b.p(0.50), 2), round(g.p(0.50), 2))
    row("p95_ack_lag_ms", round(b.p(0.95), 2), round(g.p(0.95), 2))
    row("p99_ack_lag_ms", round(b.p(0.99), 2), round(g.p(0.99), 2))
    row("avg_inflight_bytes", int(b.avg_inflight_bytes()), int(g.avg_inflight_bytes()))
    row("max_inflight_bytes", b.max_inflight_bytes(), g.max_inflight_bytes())


def main() -> None:
    random.seed(7)

    # From prompt: baseline acks every 30s (we keep that default)
    ack_interval_s = 30.0

    # Assumption: message rate & duration for a laptop benchmark
    duration_s = 20.0
    msg_rate = 200  # msgs/sec

    baseline = run_benchmark("baseline", duration_s=duration_s, msg_rate_per_s=msg_rate, ack_interval_s=ack_interval_s)
    improved = run_benchmark("improved", duration_s=duration_s, msg_rate_per_s=msg_rate, ack_interval_s=ack_interval_s)

    print_table(baseline, improved)


if __name__ == "__main__":
    main()
