"""Entrypoint for the MCP capability server (stdio transport).

Usage:
    python -m mcp_capability_plane.server.serve
"""

from __future__ import annotations

import logging

from mcp_capability_plane.config import load_config
from mcp_capability_plane.server.mcp_server import McpCapabilityServer
from mcp_capability_plane.server.registry import CapabilityRegistry
from mcp_capability_plane.services.dictionary_search import DictionarySearchService, DictionarySearchServiceV2
from mcp_capability_plane.services.greeting import GreetingService

logging.basicConfig(level=logging.INFO)


def main() -> None:
    config = load_config()
    registry = CapabilityRegistry()
    registry.register(GreetingService())
    registry.register(DictionarySearchService(http_base_url=config.web_api.mock_server_url, mode=config.mode))
    registry.register(DictionarySearchServiceV2(http_base_url=config.web_api.mock_server_url, mode=config.mode))
    server = McpCapabilityServer(registry=registry)
    server.start(transport="stdio")


if __name__ == "__main__":
    main()
