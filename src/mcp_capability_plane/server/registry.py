"""CapabilityRegistry — maps BaseService instances to MCP tool definitions."""

from __future__ import annotations

from typing import Any

from mcp_capability_plane.contracts.base_service import BaseService
from mcp_capability_plane.contracts.service_result import ServiceResult


class CapabilityRegistry:
    """Registry of capability services exposed as MCP tools."""

    def __init__(self) -> None:
        self._services: dict[str, BaseService] = {}

    def register(self, service: BaseService) -> None:
        if service.name in self._services:
            raise ValueError(f"Service already registered: {service.name}")
        self._services[service.name] = service

    def get(self, name: str) -> BaseService | None:
        return self._services.get(name)

    def list_tools(self) -> list[dict[str, Any]]:
        return [s.to_mcp_tool_definition() for s in self._services.values()]

    def list_service_names(self) -> list[str]:
        return list(self._services.keys())

    def call_tool(self, name: str, params: dict[str, Any]) -> ServiceResult:
        service = self._services.get(name)
        if service is None:
            return ServiceResult(
                data={},
                error=f"unknown tool: {name}. available: {self.list_service_names()}",
                schema_version="v1",
            )
        try:
            return service.execute(params)
        except Exception as exc:
            return ServiceResult(
                data={},
                error=f"tool execution failed: {exc}",
                schema_version=getattr(service, "schema_version", "v1"),
            )
