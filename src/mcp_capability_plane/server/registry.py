"""CapabilityRegistry — maps BaseService instances to MCP tool definitions.

Every call goes through the GovernedExecutor chokepoint (authorize →
validate → audit → execute). The registry exposes ``call_tool`` for direct
in-process callers and the MCP dispatcher routes through the same executor
via ``call_tool_as`` — there is no second path to ``BaseService.execute``.
"""

from __future__ import annotations

from typing import Any

from mcp_capability_plane.contracts.base_service import BaseService
from mcp_capability_plane.contracts.service_result import ServiceResult
from mcp_capability_plane.server.governance import (
    AuditLog,
    Caller,
    GovernedExecutor,
    VersionPolicy,
)


# Default caller used when a direct caller doesn't supply one. Unrestricted
# scope, so legacy callers (existing demos/tests) keep working. Production
# callers MUST pass an explicit Caller with a real scope.
DEFAULT_CALLER = Caller(caller_id="default", allowed_tools=frozenset({"*"}))


class CapabilityRegistry:
    """Registry of capability services exposed as MCP tools.

    ``governed`` is the single execution gate. Both ``call_tool`` and the
    MCP dispatcher's per-tool dispatcher route through it — there is no
    direct ``service.execute`` path exposed by this class.
    """

    def __init__(
        self,
        *,
        executor: GovernedExecutor | None = None,
        audit_path: str | None = None,
        version_policy: VersionPolicy | None = None,
    ) -> None:
        self._services: dict[str, BaseService] = {}
        # One executor per registry. The audit log lives on the executor so
        # every call (no matter which entry point) lands in the same log.
        # ``audit_path`` makes the log file-backed so a separate server
        # subprocess can expose its audit trail to the parent.
        if executor is not None:
            self.governed = executor
        elif audit_path is not None:
            self.governed = GovernedExecutor(audit_path=audit_path)
        else:
            self.governed = GovernedExecutor()
        # M3: version resolution policy. Default: no families, no pins,
        # no deprecations — tool names resolve to themselves.
        self.version_policy = version_policy or VersionPolicy()

    @property
    def audit_log(self) -> AuditLog:
        return self.governed.audit_log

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

    # ------------------------------------------------------------------- calls

    def call_tool(
        self,
        name: str,
        params: dict[str, Any],
        *,
        caller: Caller = DEFAULT_CALLER,
    ) -> ServiceResult:
        """Authorize → validate → execute → audit. Single path.

        ``caller`` carries the caller identity + capability scope. Defaults
        to an unrestricted caller for backward compatibility; production
        callers must pass a real scoped Caller.

        M3: version resolution happens BEFORE enforce. The policy maps
        ``(caller, name)`` → the concrete version service this caller
        should get. Deprecated versions still execute but carry a signal.
        """
        # M3: resolve version — may change which concrete service runs.
        concrete_name = self.version_policy.resolve(caller, name)
        service = self._services.get(concrete_name)
        decision = self.governed.enforce(caller, service, concrete_name, params)
        result = decision.result
        # M3: inject deprecation signal into the result.
        if self.version_policy.is_deprecated(concrete_name) and result.error is None:
            result.data["deprecated"] = True
            result.data["deprecated_version"] = service.schema_version if service else "?"
        return result

    def call_tool_as(
        self,
        caller: Caller,
        name: str,
        params: dict[str, Any],
    ) -> ServiceResult:
        """Explicit-caller form (used by MCP dispatcher + production callers)."""
        return self.call_tool(name, params, caller=caller)
