"""GreetingService — a simple non-API tool to ensure ≥2 tools on the server."""

from __future__ import annotations

from typing import Any

from mcp_capability_plane.contracts.base_service import BaseService
from mcp_capability_plane.contracts.service_result import ServiceResult


class GreetingService(BaseService):
    """Simple echo service for tool-count requirement."""

    name = "greeting"
    description = "Return a short greeting in the requested style."
    schema_version = "v1"

    @property
    def input_schema(self) -> dict[str, Any]:
        return {
            "name": {
                "type": "string",
                "description": "Name to greet.",
            },
            "style": {
                "type": "string",
                "description": "Greeting style (friendly | formal | pirate).",
                "default": "friendly",
            },
        }

    def execute(self, params: dict[str, Any]) -> ServiceResult:
        name = str(params.get("name", "world")).strip() or "world"
        style = str(params.get("style", "friendly")).strip().lower()

        if style == "formal":
            message = f"Good day, {name}."
        elif style == "pirate":
            message = f"Ahoy, {name}! Batten down the hatches!"
        else:
            message = f"Hello, {name}!"

        return ServiceResult(
            data={"message": message, "style": style},
            tokens_used=0,
            model_tier=1,
            model_name="none",
            duration_ms=1,
            schema_version=self.schema_version,
        )
