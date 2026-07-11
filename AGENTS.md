# AGENTS.md — mcp-capability-plane

## Project context
This repo is **repo E** in the AgenticPortfolios202607 suite.
Headline: **MCP-wraps-a-real-web-API** — a real MCP server whose tools wrap live web APIs, consumed cross-framework (OpenAI Agents SDK + Hermes SKILL.md adapter).

## Canonical stack
- **MCP server:** official `mcp` Python SDK bundled FastMCP lineage (`FastMCP` decorator, v1; being renamed `MCPServer` in v2 beta), version **1.28.1**, MCP spec revision **2025-03-26**.
- **Consumer #1:** OpenAI Agents SDK (`agents` package, `OpenAIChatCompletionsModel` + custom `base_url`).
- **Consumer #2:** Hermes-skill adapter (`SKILL.md` + script shelling out to the MCP client).
- **LLM:** MiMo primary (`https://api.xiaomimimo.com/v1`), MiniMax judge/cost-aggregation (`https://gpt-agent.cc/v1`).

## Hard rules
1. **Conda env:** `mcp-capability-plane` (Python 3.11). All commands must use it.
2. **No env-var mode switching.** Use `config.yaml` (`mode: real`) or `config.ci.yaml` (`mode: mock`).
3. **Regex only for structure.** Semantics → LLM.
4. **End-to-end.** The MCP server must be real and runnable; demos invoke tools through MCP transport.
5. **`config.yaml` never enters git.** Ship `config.example.yaml` + `config.yaml` (gitignored) + `config.ci.yaml` (committed).
6. **All-public + abstracted Java spec.** No real domains/endpoints in shipped code.

## Entrypoints
- `python -m mcp_capability_plane.run --all` — smoke test: starts mock HTTP + FastMCP, runs E1–E5, prints pass/fail, exits 0 iff all pass.
- `python -m mcp_capability_plane.server.serve` — runs the FastMCP server (stdio).
- `python -m mcp_capability_plane.consumers.openai_consumer` — OpenAI Agents SDK consumer demo.

## Repo layout
```
src/mcp_capability_plane/
  run.py                 # --all smoke entrypoint
  config.py              # config loader, no env-var switching
  contracts/
    service_result.py    # ServiceResult dataclass + cost_usd
    base_service.py      # BaseService ABC + to_mcp_tool_definition()
  services/
    dictionary_search.py # E2: dictionary-then-search tool (wraps web API)
    greeting.py          # E1 extra tool (non-API wrapper, for ≥2 tools)
  server/
    registry.py          # CapabilityRegistry
    mcp_server.py        # McpCapabilityServer (FastMCP wrapper)
  adapters/
    hermes_skill.py      # E3 Hermes adapter (SKILL.md + script)
  consumers/
    openai_consumer.py   # E3 OpenAI Agents SDK consumer
scripts/
  run_consumer_openai.py # standalone consumer script
  run_consumer_hermes.py # Hermes adapter invocation script
docs/
  ADR-001.md             # E6 three-way tradeoff
config.yaml              # gitignored
config.ci.yaml           # committed, mock mode
config.example.yaml      # committed, template
```
