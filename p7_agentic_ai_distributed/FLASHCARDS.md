# Flashcards

## Problem & Challenges
- Q: Why do agentic AI flows need distributed-systems discipline?  
  A: Production flows stall on retries, timeouts, back-pressure, state, replay, and observability; the “AI” isn’t the bottleneck.
- Q: What does Temporal remove for agentic flows?  
  A: It owns state, retries/backoff, timeouts, back-pressure, and history replay; tracing/metrics add observability.
- Q: Why turn an HTTP call into a Temporal Activity?  
  A: Automatic retries/backoff/timeouts absorb transient failures without try/except sprawl.
- Q: What does “StartWorkflow first” guarantee?  
  A: Intent is durably captured before any downstream call, so progress isn’t lost on crashes.

## Code Locations
- Q: Where is the durable tool entry?  
  A: `mcp_durable_tool.py:get_alerts_durable` starts the workflow then awaits the result.
- Q: Where is HTTP wrapped as an Activity with retry/timeout?  
  A: `workflows.py:GetAlertsWorkflow.run` uses `execute_activity("make_nws_request", …)` with the post’s retry policy and 40s timeout.
- Q: Where is the retry policy defined?  
  A: `workflows.py:retry_policy` (infinite retries, 2s start, 1m max, 2.0 backoff).

## Comparison & Benchmarks
- Q: Baseline vs durable—what’s the resilience difference?  
  A: Durable version gets built-in retries/timeouts/replay/back-pressure; baseline lacks these protections.
- Q: What do you trade to gain durability?  
  A: Move I/O into Activities and rely on workflow orchestration instead of in-process imperative calls.
- Q: What metric proves resilience?  
  A: Completion rate under transient failures (rate limits/500s/worker restarts) improves with the durable version.
- Q: What workload shows back-pressure benefits?  
  A: Bursty tool calls; Temporal queues tasks and workers fan out instead of collapsing the MCP server.
