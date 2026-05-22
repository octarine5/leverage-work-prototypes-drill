# Behind the Scenes: Ads Event Processing Pipeline (Prototype)

This repo packages a small, runnable playground inspired by the Netflix TechBlog post about centralizing ad event handling. It contrasts a baseline design (large opaque tokens, per-consumer decrypt/enrich) with an improved design (reference tokens + Ads Metadata Registry + centralized publisher).

## Quickstart
- Prereq: Python 3.9+ (standard library only).
- Run: `python prototype.py --ads 2000 --events-per-ad 20 --avg-trackers 12`
- Output: a table comparing baseline vs improved plus the speedup and token shrink percentages.

## What the prototype shows
- **Token shrink**: moving tracking metadata into a registry keeps client-cached tokens small.
- **Centralized work**: decrypt/enrich/hash once in a publisher instead of in every consumer.
- **Fan-out ready**: multiple consumers (frequency capping, metrics, vendor callbacks) reuse the unified event.
- **Benchmark knobs**: adjust ads, events per ad, and tracker count to see the gap widen or shrink.

## Files
- `prototype.py` – runnable harness with baseline and improved flows.
- `FLASHCARDS.md` – copy/paste study notes aligned to the post.

## Suggested experiments
- Increase `--avg-trackers` to simulate many 3P trackers; watch token bloat and redundant parsing costs dominate the baseline.
- Increase `--ads` and `--events-per-ad` to stress throughput; improved path should sustain higher events/sec.
- Drop `--events-per-ad` to a tiny number to see how low-volume cases reduce—but don’t remove—the relative benefit.

