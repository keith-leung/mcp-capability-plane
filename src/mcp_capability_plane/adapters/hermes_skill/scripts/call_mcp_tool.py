#!/usr/bin/env python3
"""Hermes adapter script — shells out to the MCP client.

This script is the Layer-2 bridge material. It:
1. Starts the MCP server (via --server-cmd) in a stdio subprocess.
2. Uses the MCP client SDK to list_tools + call_tool.
3. Prints the tool result as JSON to stdout.

Usage:
    python call_mcp_tool.py \
      --server-cmd "python -m mcp_capability_plane.server.serve" \
      --tool dictionary_search \
      --params '{"query":"cozy cafe","domain":"dining","limit":5}'
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

logger = logging.getLogger(__name__)


async def call_tool(server_cmd: str, tool_name: str, params: dict[str, Any]) -> dict[str, Any]:
    server_params = StdioServerParameters(command=sys.executable, args=server_cmd.split()[1:])
    async with stdio_client(server_params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            tools = (await session.list_tools()).tools
            available = {t.name for t in tools}
            if tool_name not in available:
                raise ValueError(f"tool {tool_name} not found. available: {sorted(available)}")
            result = await session.call_tool(tool_name, arguments=params)
            return result.model_dump()


def main() -> int:
    parser = argparse.ArgumentParser(description="Hermes MCP adapter")
    parser.add_argument("--server-cmd", required=True, help="MCP server command (after 'python').")
    parser.add_argument("--tool", required=True, help="Tool name to call.")
    parser.add_argument("--params", required=True, help="JSON object of tool params.")
    args = parser.parse_args()

    params = json.loads(args.params)
    try:
        result = asyncio.run(call_tool(args.server_cmd, args.tool, params))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
