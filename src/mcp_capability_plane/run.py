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


def _build_registry(mock_url: str) -> CapabilityRegistry:
    registry = CapabilityRegistry()
    registry.register(GreetingService())
    registry.register(DictionarySearchService(http_base_url=mock_url))
    registry.register(DictionarySearchServiceV2(http_base_url=mock_url))
    return registry


def _mcp_client_call(tool: str, params: dict[str, Any]) -> ServiceResult:
    registry = _build_registry("http://127.0.0.1:8765")
    return registry.call_tool(tool, params)


async def _run_client_test(tool: str, params: dict[str, Any]) -> ServiceResult:
    server_params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "mcp_capability_plane.server.serve"],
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
            except json.JSONDecodeError:
                parsed = {"raw": text}
            return ServiceResult(data=parsed, schema_version=parsed.get("schema_version", "v1"))


def _run_e1(registry: CapabilityRegistry, results: _Results) -> None:
    tools = registry.list_tools()
    if len(tools) < 2:
        results.fail("E1", f"expected >=2 tools, got {len(tools)}")
        return
    for tool_def in tools:
        res = registry.call_tool(tool_def["name"], {})
        if res.error:
            results.fail("E1", f"{tool_def['name']} error: {res.error}")
            return
        if not res.data:
            results.fail("E1", f"{tool_def['name']} returned empty data")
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


async def _run_e3_async() -> tuple[bool, str]:
    try:
        greeting = await _run_client_test("greeting", {"name": "Trae", "style": "friendly"})
        if greeting.error:
            return False, f"greeting error: {greeting.error}"
        # LLM-driven tool call may vary; assert a message field exists.
        gdata = greeting.data if isinstance(greeting.data, dict) else {}
        inner = gdata.get("data", {})
        if not inner.get("message"):
            return False, f"unexpected greeting output: {greeting.data}"
        search = await _run_client_test("dictionary_search", {"query": "cozy dining", "domain": "dining", "limit": 3})
        if search.error:
            return False, f"search error: {search.error}"
        return True, ""
    except Exception as exc:
        return False, str(exc)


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
    registry = _build_registry(config.web_api.mock_server_url)

    tests = args.tests or ["E1", "E2", "E3", "E4", "E5"]
    for t in tests:
        if t == "E1":
            _run_e1(registry, results)
        elif t == "E2":
            _run_e2(registry, results)
        elif t == "E3":
            try:
                ok, err = asyncio.run(_run_e3_async())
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
