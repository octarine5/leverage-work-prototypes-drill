# Twitter Ads Pacing Playground

Educational simulation of the pacing service redesign described in "How we built Twitter’s highly reliable ads pacing service." It contrasts request-based pacing inside a monolith with a time-based, sharded pacing service that publishes parameters periodically and includes reliability and storage optimizations.

## What it demonstrates
- Baseline: per-request pacing that fetches budget/spend for every ad request.
- Time-based controller: recompute every 10s per campaign, shard by account (24-way), single-writer per shard via leader election, manual override hook.
- Storage optimization: pack experiment data per campaign and prefetch to local cache to reduce remote reads (directionally matching the post’s >60% reduction claim).

## Running the prototype
Requires Python 3.10+.

```bash
python main.py
```

Outputs two illustrative benchmarks:
1) Remote ops comparison for request-based vs time-based pacing.
2) Experiment read-traffic reduction from packing + prefetch.

## File map
- `main.py` – full simulation, baselines, improvements, and benchmarks.

## Notes
- Numbers (campaign counts, request counts, latencies) are assumptions chosen for visibility and speed; they are not from the post.
- The pacing library is a placeholder; swap in your own algorithm to experiment.
