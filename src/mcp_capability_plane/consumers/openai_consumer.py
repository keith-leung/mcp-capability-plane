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


def _build_mcp_client() -> MCPServerStdio:
    return MCPServerStdio(
        params=MCPServerStdioParams(
            command=sys.executable,
            args=["-m", "mcp_capability_plane.server.serve"],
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
    model = _build_model(config_path)
    async with _build_mcp_client() as mcp_server:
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
        return {
            "final_output": str(result.final_output),
            "tool_called": True,
        }


async def call_greeting_demo(config_path: str) -> dict[str, Any]:
    model = _build_model(config_path)
    async with _build_mcp_client() as mcp_server:
        agent = Agent(
            name="greeting-agent",
            instructions="Use the greeting tool to greet the user named 'Trae' in a friendly style.",
            model=model,
            mcp_servers=[mcp_server],
        )
        result = await Runner.run(agent, "Please greet Trae.")
        return {
            "final_output": str(result.final_output),
            "tool_called": True,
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
