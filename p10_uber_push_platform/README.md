# RAMEN Push Prototype: SSE vs gRPC Acks

Small, runnable prototype that shows why Uber’s RAMEN push platform moved from SSE (HTTP/1.1) with 30s batched acks to gRPC bidirectional streaming with real-time acks. It demonstrates the delivery-state lag and inflight-memory differences between the two approaches.

## What’s Included
- `ramen_proto_benchmark.py`: In-process simulator of SSE-like unidirectional streaming with batched acks vs gRPC-like bidirectional streaming with instant acks.
- Benchmark harness prints p50/p95/p99 ack lag, inflight queue bytes (memory proxy), and ack call counts.
- Embedded “flashcards” below recap the takeaways from the prompt and this prototype.

## Run
```bash
python3 ramen_proto_benchmark.py
```
Assumes Python 3.11+ (uses `list[]` annotations). No external deps.

## How the Prototype Maps to the Prompt
- Baseline models SSE + `/ramen/ack` every 30s (delivery state can be unknown for up to 30s).
- Improved models gRPC bidirectional streaming with immediate acks on the same stream (real-time delivery visibility).
- Payload generator mixes small messages with occasional >1MB payloads to mirror the “large payload + HOL blocking risk” mentioned in the post.
- Metrics focus on ack-confirmation lag and inflight bytes, matching the post’s correctness and memory-footprint motivations. Connect-latency improvements from QUIC/Cronet are **not** modeled.

## Interpreting the Output
- Expect baseline p95/p99 ack lag to cluster near the batch interval (tens of seconds).
- Expect improved p95/p99 ack lag to be near per-message timing.
- Inflight bytes should stay much lower in the improved mode because inflight is cleared per message instead of per batch.
- Baseline will show `ack_calls > 0` (periodic `/ramen/ack`); improved keeps it at 0 because acks ride the stream.

## Flashcards (copy/paste ready)
- Problem: Batched 30s acks left delivery state unknown; time-sensitive messages couldn’t be safely resent.
- Solution: Bidirectional streaming to send real-time acks on the same stream; simpler than two HTTP/1.1 connections or per-message HTTP acks.
- Heartbeats: Need to avoid HOL blocking; gRPC enables separate streams/flow-control strategies (not modeled here).
- Concurrency: gRPC stream writes need synchronization; handle flow-control gating and shutdown cleanup (not modeled here).
- Metrics to watch: p95/p99 ack lag; inflight queue bytes; ack call overhead.
- Fallback: Rollouts need quick downgrade to SSE if gRPC paths fail (conceptual note).
