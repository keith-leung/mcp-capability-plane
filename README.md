# mcp-capability-plane

**MCP-wraps-a-real-web-API** — a real MCP server whose tools wrap live web APIs, consumed cross-framework (OpenAI Agents SDK + Hermes SKILL.md adapter).

---

## Problem

An agent needs to call an existing enterprise API. The uncomfortable questions are:
- Do you hardcode the REST call into the agent?
- What happens when you swap agent frameworks — rewrite every tool?
- What is MCP actually for, beyond hype?

Without a capability plane, every agent framework gets its own tool implementation. Swap frameworks → rewrite tools. MCP's pitch is framework-neutral tool contracts — but the demo has to *show* it: one MCP server, two different frameworks, identical tool behavior.

This repo closes two prior gaps:
1. **The contract that nothing consumed.** `base_service.py` has a clean `to_mcp_tool_definition()` helper returning the exact MCP tool contract shape — but it was never wired to a real MCP server. E delivers the running server.
2. **Framework-coupled tools.** The first pass built a pure-Python tool registry but never showed framework-neutrality. E demonstrates one server, two consumers.

---

## Construction Path — toward a governed capability plane

Tool-calling and LangGraph-based agent development are two pillars of enterprise
LLM engineering. The tutorial version of tool-calling is "define a function, let
the LLM call it." The enterprise version is a **governed control plane**: *who*
may call *what*, with *what* validated arguments, leaving *what* audit trail,
under *what* rate/approval/failure controls. A "plane" is a control layer, not a
server. This repo has both the data path (a real MCP server + real cross-framework
consumption) **and** the control layer (the `enforce` governance chokepoint,
below).

Each mechanism carries an acceptance criterion and a mutation proof (break the
mechanism → the acceptance fails), the same verification discipline used elsewhere
in this portfolio.

### Where this repo is now (honest baseline)

**Built:**
- Real FastMCP server exposing a registry of tools; real MCP round-trip.
- Cross-framework consumption: OpenAI Agents SDK (a real framework) + a Hermes
  `SKILL.md` shell-out adapter (a thin bridge, not a second full framework — the
  "two frameworks" framing is really one framework + one adapter).
- **Partial** schema versioning (E4: v1/v2 service coexistence) — no deprecation
  window, no migration, no per-caller version pinning.
- **Partial** cost observability (E5: per-tool `cost_usd` + tokens) — no error
  rate, no latency percentiles, no call-count metrics.

**Built — the governance core (M1 + M2): a single `enforce` chokepoint every tool
call passes through, applied before `execute` is reached.**
- **Authorization**: per-caller-per-tool capability scope; an out-of-scope call is
  denied before `execute`.
- **Input validation**: params checked against the service's `input_schema`
  (type / required / range / enum) server-side, before `execute` — the schema is a
  contract, not just advertised.
- **Audit**: every call (executed / denied / errored) appends exactly one immutable
  record.
- **Approval / HITL**: sensitive tools require a matching approval token before
  `execute`.
- **Rate limiting** per (caller, tool) window, and a **per-tool circuit breaker**
  so one failing tool is isolated, not cascaded.

On the real path: both `CapabilityRegistry.call_tool` and the MCP dispatcher route
through `GovernedExecutor.enforce` — there is no second path to `execute` — and a
test spy fires only past the gate, proving `execute` is never reached for a
denied/invalid call. (An earlier revision had the MCP dispatcher call
`service.execute` directly, bypassing governance; that bypass was closed.)

One demo-level cleanup remains (E-1): verify the OpenAI consumer demo's reported
`tool_called` against the actual invocation rather than a hardcoded value.

### The path (milestones by importance)

**M1 — Governed access** (authorization + immutable audit + schema validation
before execute) **and M2 — Runtime safety** (approval/HITL + per-(caller,tool)
rate limiting + per-tool circuit breaker) **are built and verified** — see the
governance-core list above. Each carries its mutation proof: remove the authz
check → the denied call executes; skip the audit append → record count < call
count; remove validation → bad args reach execute; remove a runtime control → the
sensitive call executes unapproved / the over-quota call succeeds / the failing
tool keeps being called. `execute`-not-reached is proven by a spy.

**M3 — Lifecycle & operability (matures the plane; partial today).**
Full **schema versioning**: deprecation windows, migration, per-caller version
pinning (extends E4 beyond coexistence — ties to A6). Full **observability**:
per-tool call count, error rate, latency percentiles, cost (extends E5 beyond
cost — ties to C).
- *Acceptance:* a caller pinned to v1 keeps getting v1 after v2 ships and v1 is
  marked deprecated (with a deprecation signal); the metrics surface error rate
  and p99 per tool, not just cost.
- *Mutation:* remove version pinning → the v1 caller silently gets v2; drop the
  error/latency metrics → the observability assertion fails.

**Frontier — agentic tool use (honestly not attempted).**
Tool **selection / routing** when many tools are registered (the LLM's choice
degrades with tool count) and **multi-tool orchestration** (dependencies, chains,
flow-graph control). Named as the destination; the flow-graph control problem is
open here, not solved — the same honest boundary as agentic RAG in repo D.

---

## Architecture

```
┌─────────────────────────────────────────────────────────┐
│  Agent (OpenAI Agents SDK OR Hermes skill)              │
│  calls MCP tool: "dictionary_search"                    │
└───────────────────────┬─────────────────────────────────┘
                        │ MCP transport (stdio + streamable-http, both tested)
                        ▼
┌─────────────────────────────────────────────────────────┐
│  McpCapabilityServer (FastMCP lineage: bundled MCP SDK) │
│  • CapabilityRegistry maps services → MCP tools         │
│  • Each tool's input_schema is exposed to clients       │
│  • BaseService.to_mcp_tool_definition() now has a real  │
│    consumer (the gap is closed)                          │
└───────────────────────┬─────────────────────────────────┘
                        │ HTTP (agent never sees this)
                        ▼
┌─────────────────────────────────────────────────────────┐
│  Web API (mock HTTP server in E2 demo)                  │
│  • GET /dictionary → tag IDs by intent                  │
│  • GET /search?ids=... → exact ID match, no LIKE        │
└─────────────────────────────────────────────────────────┘
```

### Components

| Component | Role |
|---|---|
| `CapabilityRegistry` | Maps `BaseService` instances → MCP tool definitions |
| `McpCapabilityServer` | FastMCP server; registers tools dynamically |
| `DictionarySearchService` | E2: wraps the mock web API via dictionary-then-search |
| `DictionarySearchServiceV2` | E4: v2 schema coexists with v1 |
| `GreetingService` | E1: simple non-API tool to ensure ≥2 tools on the server |
| `ToolCostReport` | E5: per-tool cost aggregation across N calls |
| OpenAI Agents SDK consumer | E3: framework consumer #1 |
| Hermes SKILL.md adapter | E3: framework consumer #2 (bridge material for Layer-2) |

---

## Why MCP-wraps-web-API (vs raw REST in the agent, vs pure-Python tools)

**Raw-web-API-in-agent** is framework-coupled. Every agent framework needs its own HTTP client code. Upstream API changes break every agent. There is no contract stability.

**MCP-only-pure-Python** solves the toy case but not the enterprise case. The capability plane cannot wrap existing REST/GraphQL/gRPC systems if the tools are pure Python with no HTTP translation layer.

**MCP-wraps-web-API** gives you both: a framework-neutral MCP contract *and* real system integration. The agent calls `search_knowledge_base(query)` while MCP translates to `GET /v1/search?q=...` under the hood. The 2026-04-15 OpenAI Agents SDK convergence (MCP as a first-class harness primitive) is the strongest signal that the industry is standardizing on capability contracts, not ad-hoc REST.

For the full three-way tradeoff, see [docs/ADR-001.md](docs/ADR-001.md).

---

## Architecture Decisions

### Why MCP-wraps-web-API instead of raw REST in the agent

Raw REST in the agent means every framework needs its own HTTP client, every upstream change breaks every agent, and there is no contract stability. MCP-wraps-web-API keeps the agent on a **framework-neutral contract** while the upstream API is free to evolve behind the plane. The agent never knows whether the capability is backed by REST, GraphQL, gRPC, or a mock — it only sees the MCP tool schema.

### Why official `mcp` SDK bundled FastMCP instead of PrefectHQ FastMCP 3.0

The bundled lineage tracks the **canonical SDK** and its v2 rename path (`MCPServer`). It reduces external dependencies and stays aligned with the OpenAI Agents SDK's own MCP client (`agents.mcp.MCPServerStdio`), which ships from the same SDK ecosystem.

### Why v1/v2 tool coexistence instead of a breaking change

A **versioned contract** is the core promise of a capability plane. Breaking the schema forces every consumer to update in lockstep; versioning lets v1 and v2 coexist while the plane absorbs the change. See [docs/ADR-001.md](docs/ADR-001.md) §2.C for the evidence.

### Why SKILL.md adapter instead of a full Hermes install

E provides **bridge material** — a `SKILL.md` plus a thin Python wrapper (`scripts/call_mcp_tool.py`) that shells out to the MCP client. Layer-2 assembles it into a full Hermes install. This keeps E's scope tight and avoids coupling the capability plane to a specific cognition/skill layer.

---

## Chosen stack

| Layer | Choice | Version | Why |
|---|---|---|---|
| MCP server | Official `mcp` Python SDK bundled FastMCP lineage (`FastMCP`) | v1.28.1 | Tracks the canonical SDK and the v2 rename path (`MCPServer`). |
| MCP spec revision | Pinned | 2025-03-26 | Multiple revisions since 2024 launch; explicitly documented. |
| Consumer #1 | OpenAI Agents SDK (`OpenAIChatCompletionsModel`) | 0.18.0 | MCP is a first-class harness primitive since 2026-04-15. |
| Consumer #2 | Hermes SKILL.md adapter | — | Bridge material for Layer-2; demonstrates framework-neutrality. |
| LLM | MiMo primary, MiniMax judge/cost | — | Per `shared/LLM_PROVIDERS.md`. |

---

## Setup

```bash
# 1. Create the dedicated conda env (mandatory)
conda create -n mcp-capability-plane python=3.11 -y
conda activate mcp-capability-plane

# 2. Install
pip install -e .

# 3. Configure
cp config.example.yaml config.yaml
# fill in real keys in config.yaml (mode: real)

# 4. Smoke test
python -m mcp_capability_plane.run --config config.yaml
```

### CI mode

```bash
cp config.ci.yaml config.yaml
python -m mcp_capability_plane.run --config config.yaml
```

`config.ci.yaml` is committed with `mode: mock`; `config.yaml` is gitignored.

---

## Entrypoints

| Command | What it does |
|---|---|
| `python -m mcp_capability_plane.run --config config.yaml` | Starts mock HTTP + FastMCP, runs E1–E5, prints pass/fail table, exits 0 iff all pass. |
| `python -m mcp_capability_plane.server.serve` | Runs the FastMCP server (stdio transport). |
| `pytest tests/test_http_transport.py` | Verifies streamable-http transport end-to-end (server + client + tool call). |
| `python -m mcp_capability_plane.consumers.openai_consumer` | OpenAI Agents SDK consumer demo. |
| `python scripts/run_consumer_hermes.py` | Hermes-skill adapter demo. |

---

## Evidence: E1–E6

### E1 — Real FastMCP server + capability registry

`McpCapabilityServer` starts a real `FastMCP` server. `CapabilityRegistry` maps service instances → MCP tools. An MCP client can `list_tools()` and see ≥2 registered tools (`greeting`, `dictionary_search`, `dictionary_search_v2`), and calling each returns a valid `ServiceResult` with `cost_usd` populated.

**Gap closed:** `BaseService.to_mcp_tool_definition()` now has a real consumer — the `McpCapabilityServer` + `CapabilityRegistry`.

### E2 — MCP-wraps-a-real-web-API

`DictionarySearchService.execute()` calls the mock HTTP server's `/dictionary` and `/search` endpoints. The agent never sees HTTP. The dictionary-then-search pattern works as follows: the agent fetches a dictionary of valid tag IDs first, then searches by exact ID match (no LIKE).

### E3 — Cross-framework consumption

Two framework consumers call the same tool on the same server with equivalent results:
1. **OpenAI Agents SDK consumer** — an `Agent` configured with `OpenAIChatCompletionsModel` + custom `base_url` (MiMo, no `gpt-4o-mini` fallback).
2. **Hermes SKILL.md adapter** — `SKILL.md` + `scripts/call_mcp_tool.py` shells out to the MCP client, demonstrating Layer-2 bridge material.

### E4 — Versioned tool-schema contract

`DictionarySearchServiceV2` (`schema_version = "v2"`) ships alongside `DictionarySearchService` (`schema_version = "v1"`). v1 stays callable after v2 lands. The version is exposed in both the MCP tool metadata and the `ServiceResult`.

Policy: additive changes = in-place edit; removal/rename/semantic change = new version.

### E5 — Per-tool cost observability

Every tool call returns `ServiceResult.cost_usd`. `ToolCostReport` aggregates per-tool `cost_usd` + `tokens_used` across N calls. The per-call cost record is readable by an external reader (the E↔C hook).

### E6 — ADR

[`docs/ADR-001.md`](docs/ADR-001.md) walks the three-way tradeoff (raw-web-API-in-agent vs MCP-only-pure-Python vs MCP-wraps-web-API) with the demos as evidence for the locked winner.

---

## Constraints compliance

| Rule | How satisfied |
|---|---|
| 1. Conda env `mcp-capability-plane` Python 3.11 | Created + used for all installs/tests |
| 2. No env-var mode switching | `config.yaml` `mode:` field only; CI uses `config.ci.yaml` |
| 3. Regex for structure only | Regex used for JSON field extraction, SHA-256 validation, URL parsing only |
| 4. End-to-end | Real MCP server runs; real MCP client connects and invokes tools |
| 5. `config.yaml` never enters git | `config.yaml` gitignored; `config.example.yaml` + `config.ci.yaml` committed |
| 6. All-public + abstracted Java spec | No real domains/endpoints in shipped code; dictionary pattern abstracted |

---

## Dev notes

- The `BaseService` ABC + `ServiceResult` + `to_mcp_tool_definition()` give a stable tool contract that the running MCP server consumes.
- No real endpoints or private domains are shipped; the mock HTTP server stands in for the upstream web API.
- `config.yaml` contains real API keys and is gitignored. `config.example.yaml` is the template.
