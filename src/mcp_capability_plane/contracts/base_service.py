"""BaseService ABC — the internal capability contract.

Gap being closed by E: to_mcp_tool_definition() was designed but never
wired to a real MCP server. E1's McpCapabilityServer + CapabilityRegistry
now consume it.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from typing import Any, Optional

from .service_result import ServiceResult


class BaseService(ABC):
    """Abstract base for Capability Plane services.

    Subclasses implement name / description / input_schema / execute.
    """

    @property
    @abstractmethod
    def name(self) -> str:
        ...

    @property
    @abstractmethod
    def description(self) -> str:
        ...

    @property
    @abstractmethod
    def input_schema(self) -> dict[str, Any]:
        ...

    @property
    def schema_version(self) -> str:
        return "v1"

    @abstractmethod
    def execute(self, params: dict[str, Any]) -> ServiceResult:
        ...

    def to_mcp_tool_definition(self) -> dict[str, Any]:
        """Generate MCP-compatible tool definition for this service.

        This helper was designed but never consumed — E closes that gap
        by wiring it into CapabilityRegistry + McpCapabilityServer.
        """
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": {
                "type": "object",
                "properties": self.input_schema,
            },
            "schema_version": self.schema_version,
        }

    # ------------------------------------------------------------------
    # Regex is allowed ONLY for structural parsing (JSON fields, IDs, URLs)
    # ------------------------------------------------------------------
    @staticmethod
    def extract_json_field(text: str, field: str) -> Optional[str]:
        pattern = rf'"{re.escape(field)}"\s*:\s*"([^"]+)"'
        m = re.search(pattern, text)
        return m.group(1) if m else None

    @staticmethod
    def is_valid_sha256(text: str) -> bool:
        return bool(re.fullmatch(r"[0-9a-f]{64}", text.strip().lower()))

    @staticmethod
    def parse_url_params(url: str) -> dict[str, str]:
        if "?" not in url:
            return {}
        query = url.split("?", 1)[1]
        params: dict[str, str] = {}
        for pair in query.split("&"):
            if "=" in pair:
                k, v = pair.split("=", 1)
                params[k] = v
        return params
