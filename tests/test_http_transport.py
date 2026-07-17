"""E-1 HTTP transport end-to-end test (ROUND-4).

Proves the MCP server works over streamable-http transport, not just stdio.
Starts the FastMCP server as an ASGI app on a random port, connects a real
MCP streamable-http client, lists tools, calls one, asserts non-empty result.

Mutation: if the server handler returns nothing, the tool call must fail.
"""

from __future__ import annotations

import asyncio
import json
import sys
import threading
import time
from typing import Any

import pytest

# These imports require the mcp package (official SDK).
from mcp.client.streamable_http import streamablehttp_client
from mcp.client.session import ClientSession


def _build_server():
    """Build the FastMCP server app (same registry as run.py)."""
    from mcp_capability_plane.server.mcp_server import McpCapabilityServer
    from mcp_capability_plane.server.registry import CapabilityRegistry
    from mcp_capability_plane.services.greeting import GreetingService
    from mcp_capability_plane.services.dictionary_search import DictionarySearchService

    registry = CapabilityRegistry()
    registry.register(GreetingService())
    registry.register(DictionarySearchService(http_base_url="http://127.0.0.1:8765", mode="mock"))
    server = McpCapabilityServer(registry)
    return server.mcp


@pytest.fixture(scope="module")
def http_server():
    """Start FastMCP as a streamable-http ASGI server on a free port."""
    import uvicorn
    import socket

    # Find a free port
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    mcp = _build_server()
    app = mcp.streamable_http_app()

    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    time.sleep(1.5)  # let server start

    yield f"http://127.0.0.1:{port}/mcp"

    server.should_exit = True


@pytest.mark.asyncio
async def test_http_transport_list_and_call(http_server: str):
    """Connect via streamable-http, list tools, call greeting, assert result."""
    url = http_server
    async with streamablehttp_client(url) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()

            # List tools — must see at least greeting + dictionary_search
            tools_result = await session.list_tools()
            tool_names = {t.name for t in tools_result.tools}
            assert "greeting" in tool_names, f"greeting not found: {tool_names}"
            assert "dictionary_search" in tool_names, f"dictionary_search not found: {tool_names}"

            # Call greeting tool
            raw = await session.call_tool("greeting", {"name": "HTTPTest", "style": "friendly"})
            assert raw is not None, "greeting call returned None over HTTP"
            data = raw.model_dump()
            content = data.get("content", [{}])
            text = content[0].get("text", "{}") if content else "{}"
            parsed = json.loads(text)
            # The greeting service returns data with a message field.
            assert parsed.get("data", {}).get("message") or parsed.get("message"), \
                f"greeting over HTTP returned no message: {parsed}"
