"""McpCapabilityServer — FastMCP server wired to the CapabilityRegistry.

Every MCP tool call routes through ``registry.call_tool_as`` — the governed
chokepoint — NOT through a direct ``service.execute``. An earlier revision
had the dispatcher call ``svc.execute(kwargs)`` directly, bypassing the
registry, which would have made any registry-level governance decorative
on the path agents actually use. That bypass is closed: the dispatcher is
now a thin wrapper around ``call_tool_as`` with the server's configured
caller identity.
"""

from __future__ import annotations

import inspect
import logging
from typing import Any

from mcp.server.fastmcp import FastMCP

from mcp_capability_plane.contracts.service_result import ServiceResult
from mcp_capability_plane.server.governance import Caller
from mcp_capability_plane.server.registry import CapabilityRegistry

logger = logging.getLogger(__name__)


class McpCapabilityServer:
    """Real MCP server exposing the registry's tools.

    ``caller`` is the server's configured identity — every call arriving
    through this server (stdio or streamable-http) is attributed to it.
    Its ``allowed_tools`` scope is enforced by the governor before any
    ``execute`` runs.

    Tools are registered dynamically from the registry using FastMCP.add_tool().
    Each MCP tool function is a thin dispatcher that delegates to
    ``registry.call_tool_as(caller, ...)`` — there is no direct execute.
    """

    def __init__(
        self,
        registry: CapabilityRegistry,
        name: str = "mcp-capability-plane",
        *,
        caller: Caller | None = None,
    ) -> None:
        self._registry = registry
        # Default server caller: unrestricted. Production deployments pass
        # a scoped caller so the server itself enforces a tool allowlist.
        self.caller = caller or Caller(
            caller_id="mcp-server", allowed_tools=frozenset({"*"})
        )
        self._mcp = FastMCP(name)
        self._register_tools()

    def _register_tools(self) -> None:
        for service_name in self._registry.list_service_names():
            service = self._registry.get(service_name)
            if service is None:
                continue

            # The dispatcher is the ONLY entry point for MCP tool calls.
            # It must route through registry.call_tool_as (the governed
            # chokepoint), never through service.execute directly.
            def _make_dispatcher(svc, server):
                def dispatcher(**kwargs: Any) -> dict[str, Any]:
                    result = server._registry.call_tool_as(server.caller, svc.name, kwargs)
                    return result.as_dict()
                dispatcher.__name__ = svc.name
                dispatcher.__qualname__ = svc.name
                return dispatcher

            fn = _make_dispatcher(service, self)
            # Build a signature from the service's input_schema so FastMCP
            # emits the correct JSON schema and validates arguments correctly.
            schema_props = service.input_schema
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

