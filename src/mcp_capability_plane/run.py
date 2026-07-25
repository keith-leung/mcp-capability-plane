#!/usr/bin/env python3
"""Smoke test entrypoint: `python -m mcp_capability_plane.run --all`

Starts the mock HTTP server + FastMCP server, runs E1–E5, prints a
pass/fail table, exits 0 iff all pass.

T7 whole-repo smoke.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
import threading
import time
from typing import Any

from mcp import ClientSession, StdioServerParameters, stdio_client

from mcp_capability_plane.config import load_config
from mcp_capability_plane.contracts.service_result import ServiceResult
from mcp_capability_plane.server.mock_http_server import create_server as create_mock_http_server
from mcp_capability_plane.server.mcp_server import McpCapabilityServer
from mcp_capability_plane.server.registry import CapabilityRegistry
from mcp_capability_plane.services.dictionary_search import DictionarySearchService, DictionarySearchServiceV2
from mcp_capability_plane.services.greeting import GreetingService

logger = logging.getLogger(__name__)


class _Results:
    def __init__(self) -> None:
        self.tests: dict[str, bool] = {}
        self.errors: dict[str, str] = {}

    def ok(self, name: str) -> None:
        self.tests[name] = True

    def fail(self, name: str, error: str) -> None:
        self.tests[name] = False
        self.errors[name] = error


def _start_mock_http(port: int = 8765) -> HTTPServer:
    server = create_mock_http_server(port=port)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    time.sleep(0.3)
    return server


def _build_registry(mock_url: str, mode: str = "mock") -> CapabilityRegistry:
    registry = CapabilityRegistry()
    registry.register(GreetingService())
    registry.register(DictionarySearchService(http_base_url=mock_url, mode=mode))
    registry.register(DictionarySearchServiceV2(http_base_url=mock_url, mode=mode))
    return registry


def _mcp_client_call(tool: str, params: dict[str, Any]) -> ServiceResult:
    registry = _build_registry("http://127.0.0.1:8765")
    return registry.call_tool(tool, params)


async def _run_client_test(tool: str, params: dict[str, Any], config_path: str = "config.yaml") -> ServiceResult:
    server_params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "mcp_capability_plane.server.serve", "--config", config_path],
    )
    async with stdio_client(server_params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            tools = (await session.list_tools()).tools
            available = {t.name for t in tools}
            if tool not in available:
                return ServiceResult(data={}, error=f"{tool} not found. available={sorted(available)}")
            raw = await session.call_tool(tool, arguments=params)
            data = raw.model_dump()
            content = data.get("content", [{}])
            text = content[0].get("text", "{}") if content else "{}"
            try:
                parsed = json.loads(text)
                inner_error = parsed.get("error")
            except json.JSONDecodeError:
                parsed = {"raw": text}
                inner_error = "invalid json"
            return ServiceResult(data=parsed, schema_version=parsed.get("schema_version", "v1"), error=inner_error)


def _run_e1(registry: CapabilityRegistry, results: _Results) -> None:
    tools = registry.list_tools()
    if len(tools) < 2:
        results.fail("E1", f"expected >=2 tools, got {len(tools)}")
        return
    # M3: required-field enforcement means each tool needs its required params.
    # Provide valid params per tool rather than empty {}.
    valid_params = {
        "greeting": {"name": "E1-smoke"},
        "dictionary_search": {"query": "E1 smoke test"},
        "dictionary_search_v2": {"query": "E1 smoke test"},
    }
    for tool_def in tools:
        name = tool_def["name"]
        params = valid_params.get(name, {})
        res = registry.call_tool(name, params)
        if res.error:
            results.fail("E1", f"{name} error: {res.error}")
            return
        if not res.data:
            results.fail("E1", f"{name} returned empty data")
            return
    results.ok("E1")


def _run_e2(registry: CapabilityRegistry, results: _Results) -> None:
    res = registry.call_tool("dictionary_search", {"query": "cozy dining", "domain": "dining", "limit": 5})
    if res.error:
        results.fail("E2", res.error)
        return
    items = res.data.get("items", [])
    if not items:
        results.fail("E2", "dictionary_search returned empty items")
        return
    if res.data.get("domain") != "dining":
        results.fail("E2", "domain not propagated")
        return
    results.ok("E2")


async def _run_e3_async(config_path: str = "config.yaml") -> tuple[bool, str]:
    config = load_config(config_path)

    if config.mode == "real":
        # Real mode: OpenAI Agents SDK consumer + Hermes adapter.
        # Both must hit the same MCP server and return non-empty results.
        from mcp_capability_plane.consumers.openai_consumer import call_tool_demo
        from mcp_capability_plane.adapters.hermes_skill.scripts.call_mcp_tool import call_tool

        # Consumer 1: OpenAI Agents SDK agent invokes a tool via MCPServerStdio.
        try:
            openai_result = await call_tool_demo(config_path)
            if not openai_result.get("tool_called") and not openai_result.get("final_output"):
                return False, f"OpenAI SDK consumer did not invoke tool: {openai_result}"
        except Exception as exc:
            return False, f"OpenAI SDK consumer failed: {exc}"

        # Consumer 2: Hermes SKILL.md adapter calls the same tool.
        try:
            server_cmd = "python -m mcp_capability_plane.server.serve"
            hermes_result = await call_tool(
                server_cmd=server_cmd,
                tool_name="dictionary_search",
                params={"query": "cozy dining", "domain": "dining", "limit": 3},
            )
            hermes_text = hermes_result.get("content", [{}])[0].get("text", "{}")
            hermes_parsed = json.loads(hermes_text)
            if not hermes_parsed.get("data", {}).get("items"):
                return False, f"Hermes adapter returned empty items: {hermes_parsed}"
        except Exception as exc:
            return False, f"Hermes adapter failed: {exc}"

        return True, ""

    # Mock mode: Hermes adapter (model-agnostic) + raw MCP client.
    from mcp_capability_plane.adapters.hermes_skill.scripts.call_mcp_tool import call_tool

    # Consumer 1: Hermes SKILL.md adapter.
    try:
        server_cmd = f"python -m mcp_capability_plane.server.serve --config {config_path}"
        hermes_result = await call_tool(
            server_cmd=server_cmd,
            tool_name="dictionary_search",
            params={"query": "cozy dining", "domain": "dining", "limit": 3},
        )
        hermes_text = hermes_result.get("content", [{}])[0].get("text", "{}")
        hermes_parsed = json.loads(hermes_text)
        if not hermes_parsed.get("data", {}).get("items"):
            return False, f"Hermes adapter returned empty items: {hermes_parsed}"
    except Exception as exc:
        return False, f"Hermes adapter failed: {exc}"

    # Consumer 2: raw MCP client (proves protocol works).
    try:
        raw = await _run_client_test("dictionary_search", {"query": "cozy dining", "domain": "dining", "limit": 3}, config_path)
        if raw.error:
            return False, f"raw MCP client error: {raw.error}"
        if not raw.data.get("data", {}).get("items"):
            return False, "raw MCP client returned empty items"
    except Exception as exc:
        return False, f"raw MCP client failed: {exc}"

    return True, ""


def _run_e4(registry: CapabilityRegistry, results: _Results) -> None:
    v1 = registry.get("dictionary_search")
    v2 = registry.get("dictionary_search_v2")
    if v1 is None or v2 is None:
        results.fail("E4", "v1 or v2 tool missing")
        return
    if v1.schema_version != "v1" or v2.schema_version != "v2":
        results.fail("E4", "schema_version mismatch")
        return
    r1 = registry.call_tool("dictionary_search", {"query": "dining", "domain": "dining", "limit": 3})
    r2 = registry.call_tool("dictionary_search_v2", {"query": "dining", "domain": "dining", "limit": 3, "include_facets": True})
    if r1.error or r2.error:
        results.fail("E4", f"call errors: {r1.error} / {r2.error}")
        return
    if "schema_version" not in r2.data:
        results.fail("E4", "v2 response missing schema_version")
        return
    results.ok("E4")


def _run_e5(registry: CapabilityRegistry, results: _Results) -> None:
    calls = [
        registry.call_tool("greeting", {"name": "A", "style": "friendly"}),
        registry.call_tool("greeting", {"name": "B", "style": "formal"}),
        registry.call_tool("dictionary_search", {"query": "dining", "limit": 2}),
    ]
    total_cost = 0.0
    total_tokens = 0
    for r in calls:
        total_cost += r.cost_usd
        total_tokens += r.tokens_used
    if total_cost < 0 or total_tokens < 0:
        results.fail("E5", "negative aggregates")
        return
    if not isinstance(total_cost, float) or not isinstance(total_tokens, int):
        results.fail("E5", "aggregate types wrong")
        return
    results.ok("E5")


def main() -> int:
    parser = argparse.ArgumentParser(description="E smoke test")
    parser.add_argument("--config", default="config.yaml", help="Config file path")
    parser.add_argument("--tests", nargs="*", default=None, help="Subset of E1..E5")
    args = parser.parse_args()

    logging.basicConfig(level=logging.WARNING)
    results = _Results()

    config = load_config(args.config)
    http_server = _start_mock_http(port=8765)
    registry = _build_registry(config.web_api.mock_server_url, mode=config.mode)

    tests = args.tests or ["E1", "E2", "E3", "E4", "E5"]
    for t in tests:
        if t == "E1":
            _run_e1(registry, results)
        elif t == "E2":
            _run_e2(registry, results)
        elif t == "E3":
            try:
                ok, err = asyncio.run(_run_e3_async(args.config))
                if ok:
                    results.ok("E3")
                else:
                    results.fail("E3", err)
            except Exception as exc:
                results.fail("E3", str(exc))
        elif t == "E4":
            _run_e4(registry, results)
        elif t == "E5":
            _run_e5(registry, results)

    http_server.shutdown()

    table = []
    all_ok = True
    for t in ["E1", "E2", "E3", "E4", "E5"]:
        if t not in tests:
            continue
        status = "PASS" if results.tests.get(t) else "FAIL"
        if status == "FAIL":
            all_ok = False
        err = results.errors.get(t, "")
        table.append((t, status, err))

    print("\n=== mcp-capability-plane smoke test ===")
    for name, status, err in table:
        print(f"{name}: {status}" + (f" — {err}" if err else ""))
    print(f"result: {'ALL PASS' if all_ok else 'FAILURES'}")

    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
