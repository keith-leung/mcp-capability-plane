"""Entrypoint for the MCP capability server (stdio transport).

Usage:
    python -m mcp_capability_plane.server.serve
    python -m mcp_capability_plane.server.serve --audit-path /tmp/audit.jsonl

When ``--audit-path`` is given, the registry's audit log is file-backed so
the parent process (e.g. the cross-framework consumer) can read it after a
call to prove the tool was actually invoked.
"""

from __future__ import annotations

import argparse
import logging

from mcp_capability_plane.config import load_config
from mcp_capability_plane.server.mcp_server import McpCapabilityServer
from mcp_capability_plane.server.registry import CapabilityRegistry
from mcp_capability_plane.services.dictionary_search import DictionarySearchService, DictionarySearchServiceV2
from mcp_capability_plane.services.greeting import GreetingService

logging.basicConfig(level=logging.INFO)


def main() -> None:
    parser = argparse.ArgumentParser(description="MCP capability server (stdio)")
    parser.add_argument("--config", default=None, help="Config file path")
    parser.add_argument(
        "--audit-path", default=None,
        help="If set, audit log is file-backed at this path (JSONL).",
    )
    args = parser.parse_args()

    config = load_config(args.config)
    registry = CapabilityRegistry(audit_path=args.audit_path)
    registry.register(GreetingService())
    registry.register(DictionarySearchService(http_base_url=config.web_api.mock_server_url, mode=config.mode))
    registry.register(DictionarySearchServiceV2(http_base_url=config.web_api.mock_server_url, mode=config.mode))
    server = McpCapabilityServer(registry=registry)
    server.start(transport="stdio")


if __name__ == "__main__":
    main()
