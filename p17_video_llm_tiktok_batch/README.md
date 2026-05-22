# Inferentia2 Optimization Prototype (Simulated/Illustrative)

One-screen summary (10 lines max)
- Problem: Need cost-efficient, high-performance multimodal LLM inference to scan billions of videos/day for guideline violations.
- Change: Deploy a fine-tuned middle-sized multimodal LLM on EC2 Inf2 (Inferentia2) with AWS Neuron and end-to-end optimization (tensor parallelism, batching, quantization, etc.).
- Result: Reported ~50% inference cost reduction while meeting latency requirements and sustaining billions of videos/day.
- Prototype goal: Teach how to systematically optimize inference on Inferentia2 via batching + tensor parallelism + INT8 quantization + replica packing, using a simulated benchmark harness.

## What’s here
- `main.py`: Benchmark harness comparing baseline vs optimized configs and an auto-bench grid search across tensor parallelism, static batching, INT8, n-gram filtering, and replica packing.
- `README.md`: This guide plus flashcard-style takeaways.

## Run
```bash
python main.py
```
Outputs a baseline vs optimized table (Simulated/Illustrative) and the best config found by the toy auto-bench (filters out configs with p99 > 200ms placeholder latency target).

## Assumptions & caveats
- No AWS Neuron or hardware calls; numbers are illustrative to mirror the optimization levers from the post.
- Latency target of 200ms is a placeholder; adjust in `autobench()` filter if you want to match a specific SLA.
- Synthetic workload mixes sequence lengths {256, 512, 1024} with skew toward short requests to mimic real traffic.

## Flashcards (copy/paste ready)
- Problem solved: Cost-effective, high-performance multimodal LLM inference to scan billions of videos/day.
- Measurable outcome: ~50% inference cost reduction on Inf2 while meeting latency requirements.
- Knobs explored: Tensor parallel sizes, compile configs, sequence lengths, batch sizes.
- Static batching: Improves latency/throughput by using fixed-size batches.
- Repeated n-grams filtering: Reduces inference time and improves generated text quality.
- Quantization: FP16/BF16 → INT8 to cut memory use and improve efficiency without accuracy loss (per post).
- Fit-on-accelerator goal: Enables multiple replicas per inf2.48xlarge for higher throughput.
- Parallelization beyond tensor parallel: Multi-threading and model replication across NeuronCores; parallelizing sequence steps; reusing devices.
- Where knobs live in code: See `ModelConfig` and `simulate_latency_ms()` in `main.py`.
- Auto-benchmark reference: `autobench()` grid-searches configs and enforces p99 < 200ms before scoring throughput/cost.
