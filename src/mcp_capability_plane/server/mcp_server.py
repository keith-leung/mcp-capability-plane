"""McpCapabilityServer — FastMCP server wired to the CapabilityRegistry.

E1 closes the gap: BaseService.to_mcp_tool_definition() had a consumer,
but never a real one. The registry + server now consume it.

Chosen lineage: official MCP Python SDK bundled FastMCP (v1.28.1),
MCP spec revision 2025-03-26. Tracks the canonical SDK and the v2 rename
path (MCPServer).
"""

from __future__ import annotations

import inspect
import logging
from typing import Any

from mcp.server.fastmcp import FastMCP

from mcp_capability_plane.contracts.service_result import ServiceResult
from mcp_capability_plane.server.registry import CapabilityRegistry

logger = logging.getLogger(__name__)


class McpCapabilityServer:
    """Real MCP server exposing the registry's tools.

    Tools are registered dynamically from the registry using FastMCP.add_tool().
    Each MCP tool function is a thin dispatcher that delegates to the
    corresponding BaseService.execute().

    Because FastMCP auto-generates the input schema from the Python function
    signature, we patch __signature__ on each dispatcher so the emitted MCP
    schema matches the service's declared input_schema.
    """

    def __init__(self, registry: CapabilityRegistry, name: str = "mcp-capability-plane") -> None:
        self._registry = registry
        self._mcp = FastMCP(name)
        self._register_tools()

    def _register_tools(self) -> None:
        for service_name in self._registry.list_service_names():
            service = self._registry.get(service_name)
            if service is None:
                continue

            def _make_dispatcher(svc):
                def dispatcher(**kwargs: Any) -> dict[str, Any]:
                    result = svc.execute(kwargs)
                    return result.as_dict()
                dispatcher.__name__ = svc.name
                dispatcher.__qualname__ = svc.name
                return dispatcher

            fn = _make_dispatcher(service)
            # Build a signature from the service's input_schema so FastMCP
            # emits the correct JSON schema and validates arguments correctly.
            schema_props = service.input_schema.get("properties", {})
            parameters = []
            for param_name, meta in schema_props.items():
                default = inspect.Parameter.empty
                if "default" in meta:
                    default = meta["default"]
                parameters.append(
                    inspect.Parameter(param_name, inspect.Parameter.KEYWORD_ONLY, default=default)
                )
            fn.__signature__ = inspect.Signature(parameters=parameters)

            self._mcp.add_tool(
                fn,
                name=service.name,
                description=service.description,
                structured_output=False,
            )
            # Override the generated parameters so list_tools exposes the
            # exact service contract (including descriptions/defaults).
            tool_obj = self._mcp._tool_manager._tools[service.name]
            tool_obj.parameters = {
                "type": "object",
                "properties": schema_props,
            }
            logger.debug("registered tool: %s", service.name)

    def start(self, transport: str = "stdio") -> None:
        """Start the FastMCP server.

        Args:
            transport: "stdio" (default) or "streamable-http".
        """
        logger.info("starting MCP server with transport=%s", transport)
        self._mcp.run(transport=transport)

    @property
    def mcp(self) -> FastMCP:
        return self._mcp

    @property
    def registry(self) -> CapabilityRegistry:
        return self._registry
