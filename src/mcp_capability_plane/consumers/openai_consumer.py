"""OpenAI Agents SDK consumer (E3 — cross-framework consumption).

Consumer #1: OpenAI Agents SDK Agent wired to E's MCP server via
MCPServerStdio. Model: step-3.7-flash via custom base_url
(OpenAIChatCompletionsModel + AsyncOpenAI(base_url=...)).

No gpt-4o-mini fallback.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from typing import Any

from agents import Agent, OpenAIChatCompletionsModel, Runner
from agents.mcp import MCPServerStdio, MCPServerStdioParams
from openai import AsyncOpenAI

from mcp_capability_plane.config import load_config

logger = logging.getLogger(__name__)


def _build_mcp_client(audit_path: str | None = None) -> MCPServerStdio:
    args = ["-m", "mcp_capability_plane.server.serve"]
    if audit_path is not None:
        args += ["--audit-path", audit_path]
    return MCPServerStdio(
        params=MCPServerStdioParams(
            command=sys.executable,
            args=args,
        )
    )


def _build_model(config_path: str) -> OpenAIChatCompletionsModel:
    config = load_config(config_path)
    provider = config.providers["minimax"]
    aclient = AsyncOpenAI(base_url=provider.base_url, api_key=provider.api_key)
    return OpenAIChatCompletionsModel(model="step-3.7-flash", openai_client=aclient)


async def list_tools_demo(config_path: str) -> dict[str, Any]:
    model = _build_model(config_path)
    async with _build_mcp_client() as mcp_server:
        agent = Agent(
            name="list-tools-agent",
            instructions="List all available tools and return their names.",
            model=model,
            mcp_servers=[mcp_server],
        )
        result = await Runner.run(agent, "List all available tools.")
        return {
            "final_output": str(result.final_output),
            "tools_listed": True,
        }


async def call_tool_demo(config_path: str) -> dict[str, Any]:
    """Run the dictionary-search agent. Proves the tool was REALLY invoked
    by reading the file-backed audit log the server wrote — not by a
    hardcoded ``tool_called: True``.

    The audit log is the source of truth: if dictionary_search has an
    ``executed`` audit record after this call, the tool genuinely ran.
    A previous revision hardcoded ``"tool_called": True`` regardless of
    whether the tool executed — that is removed.
    """
    import os as _os
    import tempfile as _tempfile
    from mcp_capability_plane.server.governance import AuditLog

    # Per-run audit file so concurrent runs don't collide.
    fd, audit_path = _tempfile.mkstemp(suffix=".jsonl", prefix="e_audit_")
    _os.close(fd)
    _os.unlink(audit_path)  # let the server truncate-create it

    model = _build_model(config_path)
    try:
        async with _build_mcp_client(audit_path=audit_path) as mcp_server:
            agent = Agent(
                name="dictionary-search-agent",
                instructions=(
                    "You are a helpful assistant with access to a dictionary-search tool. "
                    "When asked to search, call the dictionary_search tool."
                ),
                model=model,
                mcp_servers=[mcp_server],
            )
            result = await Runner.run(
                agent,
                "Search for cozy dining options near downtown. Use the dictionary_search tool.",
            )
    finally:
        pass

    # Read the audit log the server wrote. This is the proof the tool ran.
    records = AuditLog.read_file(audit_path)
    dict_search_executed = any(
        r.get("tool") == "dictionary_search" and r.get("outcome") == "executed"
        for r in records
    )
    # Capture the actual args the tool saw (proves it wasn't a stub).
    dict_search_args = next(
        (r.get("args_summary") for r in records
         if r.get("tool") == "dictionary_search" and r.get("outcome") == "executed"),
        None,
    )

    try:
        _os.unlink(audit_path)
    except OSError:
        pass

    return {
        "final_output": str(result.final_output),
        "tool_called": dict_search_executed,  # now driven by audit, not hardcoded
        "audit_records": len(records),
        "dict_search_args": dict_search_args,
    }


async def call_greeting_demo(config_path: str) -> dict[str, Any]:
    """Greeting agent — also audit-driven (no hardcoded tool_called)."""
    import os as _os
    import tempfile as _tempfile
    from mcp_capability_plane.server.governance import AuditLog

    fd, audit_path = _tempfile.mkstemp(suffix=".jsonl", prefix="e_audit_")
    _os.close(fd)
    _os.unlink(audit_path)

    model = _build_model(config_path)
    try:
        async with _build_mcp_client(audit_path=audit_path) as mcp_server:
            agent = Agent(
                name="greeting-agent",
                instructions="Use the greeting tool to greet the user named 'Trae' in a friendly style.",
                model=model,
                mcp_servers=[mcp_server],
            )
            result = await Runner.run(agent, "Please greet Trae.")
    finally:
        pass

    records = AuditLog.read_file(audit_path)
    greeting_executed = any(
        r.get("tool") == "greeting" and r.get("outcome") == "executed"
        for r in records
    )
    try:
        _os.unlink(audit_path)
    except OSError:
        pass

    return {
        "final_output": str(result.final_output),
        "tool_called": greeting_executed,
        "audit_records": len(records),
    }


def main() -> int:
    logging.basicConfig(level=logging.INFO)
    config_path = sys.argv[1] if len(sys.argv) > 1 else "config.yaml"
    action = sys.argv[2] if len(sys.argv) > 2 else "all"

    async def run() -> int:
        if action in ("list", "all"):
            print("=== OpenAI Agents SDK consumer: list_tools ===")
            try:
                out = await list_tools_demo(config_path)
                print(json.dumps(out, ensure_ascii=False, indent=2))
            except Exception as exc:
                print(f"list_tools_demo failed: {exc}", file=sys.stderr)
                return 1

        if action in ("call", "all"):
            print("=== OpenAI Agents SDK consumer: call_tool ===")
            try:
                out = await call_tool_demo(config_path)
                print(json.dumps(out, ensure_ascii=False, indent=2))
            except Exception as exc:
                print(f"call_tool_demo failed: {exc}", file=sys.stderr)
                return 1

        if action in ("greeting", "all"):
            print("=== OpenAI Agents SDK consumer: greeting ===")
            try:
                out = await call_greeting_demo(config_path)
                print(json.dumps(out, ensure_ascii=False, indent=2))
            except Exception as exc:
                print(f"call_greeting_demo failed: {exc}", file=sys.stderr)
                return 1

        return 0

    raise SystemExit(asyncio.run(run()))


if __name__ == "__main__":
    main()
