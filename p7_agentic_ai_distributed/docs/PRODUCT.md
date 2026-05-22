# PRODUCT.md — p7 Agentic AI Distributed (Durable MCP Tool Calls)

> Status: Wave-3 prototype. HTTP layer + retry sim real; Temporal worker scaffolded.
> Owner: Agent Platform. Last reviewed: 2026-05-21.

## 1. Problem

Agentic LLM applications call external tools (search, calc, fetch, MCP servers)
inside long-running reasoning loops. A single dropped HTTP, OOM in a tool
process, or a rate-limit burst from an upstream provider corrupts the agent's
state and forces the user to restart the conversation. Three pain points:

1. **Tool calls are not durable.** A 504 from a 3rd-party API mid-loop loses
   minutes of agent work and the context window built up to that point.
2. **Retry logic is ad-hoc.** Every agent author re-implements exponential
   backoff, timeout, idempotency keys — inconsistently and usually wrong.
3. **No visibility under burst.** When 200 agents simultaneously call the same
   MCP tool, we lack queueing, back-pressure, and per-tenant accounting.

The fix: wrap each MCP tool invocation as a Temporal Workflow. The first
operation is `StartWorkflow`; the actual HTTP call runs as an Activity with a
declarative retry policy. State is persisted in Temporal history, so a worker
crash is invisible to the agent.

## 2. Personas

| Persona | Goal | Top concern |
|---|---|---|
| **AI application engineer** | Ship an agent that calls 5–20 tools per turn without writing retry/timeout boilerplate | Tool call success rate, p99 latency, error surface to the LLM |
| **Ops / on-call** | Run the tool gateway at 99.95% with bounded blast radius from a misbehaving upstream | Worker saturation, queue depth, Temporal history retention |
| **FinOps** | Forecast and chargeback per-tenant cost for tool calls and underlying LLM tokens | `tool_invocations_total{tenant,tool}`, retry amplification, idle worker cost |

## 3. Top Features

| # | Feature | Why it matters | Slice |
|---|---|---|---|
| F1 | **`POST /tools/invoke`** with durable retry | Single endpoint for agents; transient failures invisible | Wave-3 stub (in-memory retry sim) |
| F2 | **Temporal workflow per tool call** | Crash-safe; replay from history; declarative retry policy | Wave-4 — wire `mcp_durable_tool.py` |
| F3 | **Per-tenant task queues + rate limits** | Isolate noisy neighbors; FinOps chargeback | Wave-5 |
| F4 | **Idempotency keys** | Safe retry of non-idempotent tools (writes) | Wave-4 |
| F5 | **Observability built-in** | Prometheus + OTel; workflow-level traces | Wave-3 |
| F6 | **Tool catalog / MCP registry** | Hot-add tools without redeploy | Wave-5 |

## 4. Non-goals

- Training or fine-tuning the agent LLM — handled by p19.
- Tool authoring SDK — we accept MCP-compatible tool servers as-is.
- Multi-region active-active — single Temporal namespace per region.

## 5. KPIs

| Metric | Target | Measured via |
|---|---|---|
| Tool invocation success rate (post-retry) | > 99.5% | `_invocations[*].status == ok` |
| p99 tool call latency (excluding tool work) | < 200 ms gateway overhead | `http_request_duration_seconds` |
| Retry amplification | < 1.15× | `mean(retries)` per invocation |
| Worker queue depth p99 | < 50 | Temporal SDK metrics |
| Cost per 1k tool calls | < $0.02 gateway-side | FinOps export |
