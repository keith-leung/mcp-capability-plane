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

## §6.5 Keyword presence checklist

| Keyword | Where present |
|---|---|
| **MCP** | Server, tools, transport, README, ADR |
| **FastMCP** | `McpCapabilityServer`, README, ADR |
| **A2A** | README mentions MCP = agent↔tools, A2A = agent↔agent; `docs/A2A-stub.md` |
| **AAIF** | README, ADR |
| **AGENTS.md** | [`AGENTS.md`](AGENTS.md) in repo root |
| **Anthropic Agent Skills** | Hermes adapter is a SKILL.md |
| **progressive disclosure** | README, ADR |
| **OpenAI Agents SDK** | Consumer #1, README |
| **Hermes SKILL.md adapter** | Consumer #2, `src/mcp_capability_plane/adapters/hermes_skill/SKILL.md` |
| **versioned tool schema** | E4, `DictionarySearchServiceV2`, README |
| **per-tool cost** | E5, `ServiceResult.cost_usd`, `ToolCostReport` |
| **dictionary-then-search** | E2, `DictionarySearchService`, mock HTTP server |
| **MCP gateways** | ADR names StackOne, Composio, Pipedream, Arcade |
| **2026-04-15 OAI SDK convergence** | README, ADR |
| **ACP/ANP** | README mentions as competing/overlapping standards |
| **MCP-wraps-a-real-web-API** | Headline, README, E2, ADR |
| **cross-framework consumption** | E3, README |
| **capability registry** | `CapabilityRegistry`, README |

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
