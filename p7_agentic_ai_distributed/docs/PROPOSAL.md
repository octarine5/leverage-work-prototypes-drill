# Durable Agentic AI on Temporal — Proposal

> One-pager that answers: who needs this, how big is the prize, what infra leverage does the design unlock.

## 1. Business use case

**Problem.** Agentic AI tools that wrap MCP-style tool calls (think: an agent fetching weather alerts, calling a partner API, doing retrieval-augmented generation) crash, retry naively, and lose state on the first transient network blip. Tool authors hand-roll retry/backoff in every handler; under burst load there's no back-pressure; completion rates under realistic failure injection (30% transient errors) drop below 70%. We need a durable substrate for agentic tool calls without rewriting every tool.

**Primary users / consumers.** ML agent developers, internal-tool builders shipping MCP servers, and customer-support automation. Operators are the AI platform team running the Temporal cluster.

**Existing alternatives.** Naive async HTTP in tool handler (no durability), bespoke retry/backoff (per-tool drift), managed agent frameworks like LangGraph/CrewAI (no durability semantics), Temporal in-house (right primitive, but no agent-shaped wrapper).

**Success criteria (12-month).** ≥99% tool-call completion rate under 30% transient failure injection; agent decision latency p99 < 800 ms (incl. workflow start overhead); zero state loss on worker crash; coordination overhead < 15% of total latency.

## 2. Opportunity sizing

| Layer | Definition | Value | Source / Assumption |
|---|---|---|---|
| **TAM** | Agentic AI infra + tool-orchestration platforms | $15B | 2026 agent infra forecast (a16z/IDC) |
| **SAM** | Enterprise durable-agent platforms | $3B | F500 + tech-platform slice |
| **SOM** | 3-year capture | $35M | Internal agent platform + 2 design partners |
| **Internal value** | Reliability + dev time | $10M/yr | 5 FTE off retry plumbing + reduced incident toil |

**Demand signal.** Three internal agent teams (support, dev-tools, ops-automation) committed to migrate ~200 tool integrations once durable substrate is GA.

## 3. Infra performance boost (quantified)

Baseline = direct HTTP-in-tool-handler with naive retry.

| Metric | Baseline | Target (this service) | Δ | How |
|---|---|---|---|---|
| Completion rate (30% fail injection) | 65-70% | ≥99% | + | Temporal Activity retry (max_attempts=0, 2s→1m backoff) |
| Agent decision latency p99 | 1500 ms | <800 ms | -47% | Workflow start latency + persistent worker pool |
| Coordination overhead | ~40% of latency | <15% | -25 pp | Persistent worker; no fresh process per call |
| State loss on crash | ~one in 50 calls | 0 | + | Workflow history replay |
| Throughput | 100/s | 1000/s | +10x | Task queue + worker scale-out |
| Cost per 1M durable calls | $20 | $7 | -65% | Higher utilization, batched commits |

**Why these numbers are achievable.**
- Temporal's history-backed Workflow + Activity model gives durable retries for free; we just need to wrap the tool call.
- Persistent worker pool eliminates fresh-process per call (the main coordination tax).
- Activity retry config matches the post: infinite attempts, 2s start, 1m max, 2.0 coef, 40s schedule-to-close.

## 4. Risk & non-goals

- **Non-goals.** No LLM inference itself (we orchestrate calls, not host models); no graph-of-agents coordination in v1; no streaming agent output.
- **Top risks.** Temporal cluster scale & ops burden; history store growth; back-pressure tuning on long-running activities.
- **Migration cost.** ~1 week per tool team to wrap existing handler in a workflow.

## 5. Decision asks

- [ ] Headcount: 3 eng for 6 months (1 platform, 1 SRE, 1 SDK/devexp).
- [ ] Budget: $500k for Temporal cluster + history storage.
- [ ] Cross-team dependency from: MCP tool maintainers, agent app teams.

---
*Last updated: 2026-05-21. Owner: AI Platform / Durable Agents.*
