"""Governance layer — the single chokepoint every tool call must pass through.

Three concerns, applied in order BEFORE the service's ``execute`` is reached:

  1. **Authorization** — caller must have the tool in its scope. Out-of-scope
     ⇒ denied, ``execute`` never called.
  2. **Input validation** — params checked against the service's
     ``input_schema`` (type / required / minimum / maximum / enum). Invalid
     ⇒ denied, ``execute`` never called.
  3. **Audit** — every call (executed / denied / error) appends one immutable
     record. Denials and errors are audited too, not just successes.

Both ``CapabilityRegistry.call_tool`` and the MCP dispatcher route through
``GovernedExecutor.enforce`` — there is no second path to ``execute``. This
is deliberate: an earlier revision had the MCP dispatcher call
``service.execute`` directly, bypassing the registry, which would have made
any registry-level governance decorative.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

from mcp_capability_plane.contracts.base_service import BaseService
from mcp_capability_plane.contracts.service_result import ServiceResult


# ---------------------------------------------------------------------------
# Caller identity.
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Caller:
    """A caller identity + its capability scope.

    ``allowed_tools`` is the set of tool names this caller may invoke. The
    sentinel ``"*"`` means unrestricted (used by tests / superuser callers
    where per-tool scoping would obscure what's being tested).

    ``approval_tokens`` (M2) carries human-in-the-loop approval tokens the
    caller has been granted. A sensitive tool requires a matching token
    (or a wildcard token) to execute. Empty by default — most callers
    have no approvals and therefore cannot invoke sensitive tools.
    """
    caller_id: str
    allowed_tools: frozenset[str]
    approval_tokens: frozenset[str] = frozenset()

    def can_call(self, tool: str) -> bool:
        return "*" in self.allowed_tools or tool in self.allowed_tools

    def has_approval(self, required_token: str) -> bool:
        """True if the caller holds the required approval token (or "*")."""
        return "*" in self.approval_tokens or required_token in self.approval_tokens


# ---------------------------------------------------------------------------
# Audit log — append-only, queryable.
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class AuditRecord:
    """One immutable audit entry."""
    caller_id: str
    tool: str
    args_summary: str
    outcome: str               # "executed" | "denied" | "error"
    denial_reason: str = ""    # populated when outcome != "executed"
    latency_ms: int = 0
    ts: str = ""
    cost_usd: float = 0.0      # M3: per-call cost for metrics aggregation

    def as_dict(self) -> dict[str, Any]:
        return {
            "caller_id": self.caller_id,
            "tool": self.tool,
            "args_summary": self.args_summary,
            "outcome": self.outcome,
            "denial_reason": self.denial_reason,
            "latency_ms": self.latency_ms,
            "ts": self.ts,
            "cost_usd": self.cost_usd,
        }


class AuditLog:
    """Append-only audit log. Records cannot be mutated or removed.

    Optional ``path`` makes the log file-backed: every ``append`` also
    writes a JSON line to disk. This is how a separate process (the MCP
    server subprocess started by MCPServerStdio) can expose its audit
    trail to the parent consumer process — the consumer reads the file
    after the call to prove the tool was actually invoked.
    """

    def __init__(self, *, path: str | None = None) -> None:
        self._records: list[AuditRecord] = []
        self._path = path
        if path is not None:
            # Truncate at construction so each server run starts clean
            # (the parent process inspects the file after the run).
            import os as _os
            _os.makedirs(_os.path.dirname(path) or ".", exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("")  # truncate

    def append(self, record: AuditRecord) -> None:
        self._records.append(record)
        if self._path is not None:
            import json as _json
            with open(self._path, "a", encoding="utf-8") as fh:
                fh.write(_json.dumps(record.as_dict(), ensure_ascii=False) + "\n")

    def all(self) -> list[AuditRecord]:
        return list(self._records)

    def for_tool(self, tool: str) -> list[AuditRecord]:
        return [r for r in self._records if r.tool == tool]

    def for_caller(self, caller_id: str) -> list[AuditRecord]:
        return [r for r in self._records if r.caller_id == caller_id]

    def __len__(self) -> int:
        return len(self._records)

    @classmethod
    def read_file(cls, path: str) -> list[dict[str, Any]]:
        """Read a file-backed audit log from disk (parent-process side)."""
        import json as _json
        import os as _os
        if not _os.path.exists(path):
            return []
        out: list[dict[str, Any]] = []
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(_json.loads(line))
                except Exception:
                    continue
        return out


# ---------------------------------------------------------------------------
# Schema-driven input validator (generic, not per-service hardcoded).
# ---------------------------------------------------------------------------

class InputValidator:
    """Validate ``params`` against a service's ``input_schema``.

    The schema is the contract declared by the service (a flat dict of
    ``{param_name: {type, required, minimum, maximum, enum, default}}``).
    The validator is generic: it reads only the schema, so adding a new
    service or field doesn't require touching validation code. This is
    what stops the check from being bypassed by a service that "forgot"
    to hardcode its own if-statements.
    """

    # JSON-schema type → Python isinstance check.
    _TYPE_CHECKS = {
        "string": lambda v: isinstance(v, str),
        "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
        "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
        "boolean": lambda v: isinstance(v, bool),
        "array": lambda v: isinstance(v, list),
        "object": lambda v: isinstance(v, dict),
    }

    @classmethod
    def validate(cls, service: BaseService, params: dict[str, Any]) -> tuple[bool, str]:
        """Return (ok, reason). reason is "" when ok."""
        schema = service.input_schema
        # Apply defaults first so a missing optional field doesn't trip the
        # type check below. Required fields with no default stay missing.
        filled = dict(params)
        for param_name, meta in schema.items():
            if param_name not in filled and "default" in meta:
                filled[param_name] = meta["default"]
        # M3: Required-field enforcement. A field is required if it has no
        # ``default`` AND is not explicitly marked ``required: false``.
        # A field explicitly marked ``required: true`` is required even if
        # it has a default. This closes the M1 gap where missing required
        # fields were silently passed through.
        for param_name, meta in schema.items():
            has_default = "default" in meta
            explicit_required = meta.get("required")
            is_required = explicit_required if explicit_required is not None else (not has_default)
            if is_required and param_name not in filled:
                return False, f"{param_name}: required field missing"
        # Type + range + enum checks against declared fields.
        for param_name, meta in schema.items():
            if param_name not in filled:
                continue
            value = filled[param_name]
            declared_type = meta.get("type")
            if declared_type and declared_type in cls._TYPE_CHECKS:
                check = cls._TYPE_CHECKS[declared_type]
                # Coerce int↔number leniently only for "number" declarations
                # receiving ints (a common client convenience). Strict for
                # everything else.
                if declared_type == "number" and isinstance(value, int) and not isinstance(value, bool):
                    pass  # int is acceptable where number is declared
                elif not check(value):
                    return False, (
                        f"{param_name}: expected {declared_type}, got {type(value).__name__}"
                    )
            if "minimum" in meta and isinstance(value, (int, float)) and not isinstance(value, bool):
                if value < meta["minimum"]:
                    return False, f"{param_name}: {value} < minimum {meta['minimum']}"
            if "maximum" in meta and isinstance(value, (int, float)) and not isinstance(value, bool):
                if value > meta["maximum"]:
                    return False, f"{param_name}: {value} > maximum {meta['maximum']}"
            if "enum" in meta and value not in meta["enum"]:
                return False, f"{param_name}: {value!r} not in enum {meta['enum']}"
        return True, ""


# ---------------------------------------------------------------------------
# M2 runtime-safety controls — approval, rate-limit, circuit-breaker.
# All three are consulted by ``GovernedExecutor.enforce`` AFTER M1's
# authorization + validation, BEFORE execute. Each is a standalone,
# independently-configurable policy object so the chokepoint stays
# generic (no per-tool hardcoded if-statements).
# ---------------------------------------------------------------------------

class ApprovalPolicy:
    """Sensitive-tool approval gate (human-in-the-loop).

    A tool is sensitive if its name is in ``sensitive_tools``. A sensitive
    tool requires the caller to hold an approval token whose name matches
    the tool (or the wildcard ``"*"`` token). Non-sensitive tools are
    always approved.

    Configuration is declarative (a set of tool names), not per-call.
    """

    def __init__(self, sensitive_tools: frozenset[str] = frozenset()) -> None:
        self.sensitive_tools = frozenset(sensitive_tools)

    def is_sensitive(self, tool: str) -> bool:
        return tool in self.sensitive_tools

    def approve(self, caller: Caller, tool: str) -> tuple[bool, str]:
        """Return (ok, reason). reason is "" when ok."""
        if not self.is_sensitive(tool):
            return True, ""
        # Sensitive: caller must hold a token matching the tool name or "*".
        # The token convention is "<tool>:approved" — caller has been
        # explicitly granted approval for this tool.
        required = f"{tool}:approved"
        if caller.has_approval(required) or caller.has_approval("*:approved"):
            return True, ""
        return False, (
            f"approval: tool {tool!r} is sensitive; caller "
            f"{caller.caller_id!r} lacks approval token {required!r}"
        )


class RateLimiter:
    """Per-(caller, tool) fixed-window rate limit.

    Each (caller_id, tool) pair gets its own counter over a window. Once
    the counter reaches ``limit``, further calls in the same window are
    denied. Counters are independent across callers and across tools —
    exhausting one tool's quota does not affect another tool's.
    """

    def __init__(self, *, limit: int, window_seconds: float) -> None:
        self.limit = limit
        self.window_seconds = window_seconds
        # key=(caller_id, tool) → [window_start_ns, count]
        self._counts: dict[tuple[str, str], list] = {}

    def check(self, caller: Caller, tool: str) -> tuple[bool, str]:
        """Return (ok, reason). Increments the counter if allowed."""
        import time as _time
        key = (caller.caller_id, tool)
        now = _time.monotonic_ns()
        entry = self._counts.get(key)
        if entry is None or (now - entry[0]) / 1e9 >= self.window_seconds:
            # New window.
            self._counts[key] = [now, 1]
            return True, ""
        # Same window.
        if entry[1] >= self.limit:
            return False, (
                f"rate_limit: ({caller.caller_id}, {tool}) reached limit "
                f"{self.limit}/{self.window_seconds}s"
            )
        entry[1] += 1
        return True, ""


class CircuitBreaker:
    """Per-tool circuit breaker.

    A tool that fails ``failure_threshold`` times consecutively opens its
    circuit; subsequent calls are short-circuited (denied) without
    reaching execute. After ``recovery_seconds`` the circuit goes half-open
    and one probe call is allowed; if it succeeds the circuit closes, if it
    fails it re-opens. Circuits are per-tool — one tool tripping does NOT
    affect any other tool.
    """

    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"

    def __init__(
        self, *,
        failure_threshold: int = 5,
        recovery_seconds: float = 30.0,
    ) -> None:
        self.failure_threshold = failure_threshold
        self.recovery_seconds = recovery_seconds
        # tool → {state, failures, opened_at_ns}
        self._breakers: dict[str, dict[str, Any]] = {}

    def _state_of(self, tool: str) -> dict[str, Any]:
        if tool not in self._breakers:
            self._breakers[tool] = {
                "state": self.CLOSED, "failures": 0, "opened_at_ns": 0,
            }
        return self._breakers[tool]

    def allow(self, tool: str) -> tuple[bool, str]:
        """Return (ok, reason). reason is "" when ok."""
        import time as _time
        b = self._state_of(tool)
        if b["state"] == self.OPEN:
            now = _time.monotonic_ns()
            if (now - b["opened_at_ns"]) / 1e9 >= self.recovery_seconds:
                # Transition to half-open: allow one probe.
                b["state"] = self.HALF_OPEN
            else:
                return False, (
                    f"circuit_open: tool {tool!r} circuit is open "
                    f"(failures={b['failures']})"
                )
        return True, ""

    def record_success(self, tool: str) -> None:
        b = self._state_of(tool)
        b["failures"] = 0
        b["state"] = self.CLOSED

    def record_failure(self, tool: str) -> None:
        import time as _time
        b = self._state_of(tool)
        b["failures"] += 1
        if b["state"] == self.HALF_OPEN:
            # Probe failed: re-open.
            b["state"] = self.OPEN
            b["opened_at_ns"] = _time.monotonic_ns()
        elif b["failures"] >= self.failure_threshold:
            b["state"] = self.OPEN
            b["opened_at_ns"] = _time.monotonic_ns()

    def state(self, tool: str) -> str:
        return self._state_of(tool)["state"]


# ---------------------------------------------------------------------------
# M3 lifecycle — version policy (pin-to-version + deprecation).
# ---------------------------------------------------------------------------

class VersionPolicy:
    """Version resolution: pin callers to a version, signal deprecation.

    A "family" is the logical tool name shared by versions (e.g.
    ``dictionary_search`` is the family for ``dictionary_search`` v1 and
    ``dictionary_search_v2``). The registry stores each version under its
    concrete name; the policy maps ``(family, caller)`` → concrete name.

    - ``pin_versions``: caller_id → {family: version_tag}. A pinned caller
      always gets that version, even after a newer one is registered.
    - ``deprecated``: set of concrete tool names that are deprecated.
      Calling a deprecated tool still succeeds, but the result carries a
      ``deprecated: True`` flag and the audit record's denial_reason field
      carries the deprecation marker.
    - ``latest_by_family``: family → concrete name of the newest version.
      Callers without a pin get this.
    """

    def __init__(
        self,
        *,
        families: dict[str, list[str]] | None = None,
        pin_versions: dict[str, dict[str, str]] | None = None,
        deprecated: set[str] | None = None,
    ) -> None:
        # families: family_name → [concrete_name_v1, concrete_name_v2, ...]
        # ordered oldest-first (last = latest).
        self._families = families or {}
        self._pin_versions = pin_versions or {}
        self._deprecated = deprecated or set()

    def register_family(self, family: str, concrete_names: list[str]) -> None:
        """Declare a family and its versions (oldest-first)."""
        self._families[family] = list(concrete_names)

    def pin_caller(self, caller_id: str, family: str, version_tag: str) -> None:
        """Pin a caller to a specific version tag within a family."""
        self._pin_versions.setdefault(caller_id, {})[family] = version_tag

    def mark_deprecated(self, concrete_name: str) -> None:
        self._deprecated.add(concrete_name)

    def resolve(self, caller: Caller, name: str) -> str:
        """Resolve a (possibly family-level) tool name to the concrete
        version this caller should get.

        If ``name`` is a family with multiple versions:
          - pinned caller → the pinned version's concrete name
          - unpinned caller → latest (last in the family list)
        If ``name`` is not a family (a plain tool), return as-is.
        """
        if name not in self._families:
            return name
        versions = self._families[name]
        if not versions:
            return name
        # Check pin.
        pin = self._pin_versions.get(caller.caller_id, {}).get(name)
        if pin:
            # pin is a version tag like "v1" or "v2"; find the concrete
            # name whose schema_version matches.
            # Convention: concrete name ends with the tag or is the family
            # itself for v1.
            for concrete in versions:
                if concrete.endswith(f"_{pin}") or (pin == "v1" and concrete == name):
                    return concrete
        # Unpinned → latest (last entry).
        return versions[-1]

    def is_deprecated(self, concrete_name: str) -> bool:
        return concrete_name in self._deprecated


# ---------------------------------------------------------------------------
# M3 observability — metrics reporter (aggregates from audit log).
# ---------------------------------------------------------------------------

class MetricsReporter:
    """Aggregate per-tool metrics from the audit log.

    The audit log already records outcome + latency_ms for every call.
    This reporter reads those records and computes call_count, error_rate,
    latency p50/p95/p99, and total_cost (if cost_usd is present on
    ServiceResult — M3 adds it to AuditRecord).
    """

    @staticmethod
    def _percentile(sorted_values: list[int], pct: float) -> int:
        if not sorted_values:
            return 0
        idx = int(len(sorted_values) * pct / 100)
        if idx >= len(sorted_values):
            idx = len(sorted_values) - 1
        return sorted_values[idx]

    @classmethod
    def report(cls, audit_log: AuditLog) -> dict[str, dict[str, Any]]:
        """Return {tool: {call_count, error_rate, p50, p95, p99, total_cost}}."""
        records = audit_log.all()
        # Group by tool.
        by_tool: dict[str, list[AuditRecord]] = {}
        for r in records:
            by_tool.setdefault(r.tool, []).append(r)
        report: dict[str, dict[str, Any]] = {}
        for tool, recs in by_tool.items():
            n = len(recs)
            errors = sum(1 for r in recs if r.outcome in ("error", "denied"))
            executed = [r for r in recs if r.outcome == "executed"]
            latencies = sorted(r.latency_ms for r in recs)
            costs = [r.cost_usd for r in recs]
            report[tool] = {
                "call_count": n,
                "executed_count": len(executed),
                "error_count": sum(1 for r in recs if r.outcome == "error"),
                "denied_count": sum(1 for r in recs if r.outcome == "denied"),
                "error_rate": round(errors / n, 3) if n else 0.0,
                "p50_latency_ms": cls._percentile(latencies, 50),
                "p95_latency_ms": cls._percentile(latencies, 95),
                "p99_latency_ms": cls._percentile(latencies, 99),
                "total_cost_usd": round(sum(costs), 6),
            }
        return report


# ---------------------------------------------------------------------------
# The chokepoint.
# ---------------------------------------------------------------------------

@dataclass
class EnforcementDecision:
    """Outcome of one ``enforce`` call."""
    result: ServiceResult
    outcome: str             # "executed" | "denied" | "error"
    denial_reason: str = ""
    latency_ms: int = 0


class GovernedExecutor:
    """The single execution gate. Both the registry and the MCP dispatcher
    must route through ``enforce`` — there is no other path to execute.

    ``execute_spy`` is an optional callable invoked AFTER authorization and
    validation pass, immediately before the real ``service.execute``. Tests
    use it to count how many times execute was reached; the spy is NOT a
    substitute for authorization — it sits behind the gate, so it can only
    fire when the gate has already allowed the call through.
    """

    def __init__(
        self,
        audit_log: AuditLog | None = None,
        *,
        audit_path: str | None = None,
        execute_spy: Callable[[str, dict[str, Any]], None] | None = None,
        approval_policy: ApprovalPolicy | None = None,
        rate_limiter: RateLimiter | None = None,
        circuit_breaker: CircuitBreaker | None = None,
    ) -> None:
        # If both supplied, the explicit audit_log wins (caller owns it).
        # If only audit_path, build a file-backed AuditLog around it.
        if audit_log is not None:
            self.audit_log = audit_log
        elif audit_path is not None:
            self.audit_log = AuditLog(path=audit_path)
        else:
            self.audit_log = AuditLog()
        self._execute_spy = execute_spy
        # M2 runtime-safety controls. Each defaults to a permissive policy
        # (no sensitive tools, no rate limit, breakers always closed) so
        # legacy callers and M1 behavior are unchanged unless configured.
        self.approval_policy = approval_policy or ApprovalPolicy()
        self.rate_limiter = rate_limiter  # None = no rate limiting
        self.circuit_breaker = circuit_breaker or CircuitBreaker(
            failure_threshold=10**9,  # effectively disabled unless overridden
        )

    def enforce(
        self,
        caller: Caller,
        service: BaseService | None,
        tool: str,
        params: dict[str, Any],
    ) -> EnforcementDecision:
        """Authorize → validate → execute → audit. Single path."""
        started_ns = _now_ns()
        # Unknown tool → denied (audited).
        if service is None:
            return self._deny(
                caller, tool, params, started_ns,
                reason=f"unknown tool: {tool}",
            )
        # 1. Authorization — BEFORE execute.
        if not caller.can_call(tool):
            return self._deny(
                caller, tool, params, started_ns,
                reason=f"caller {caller.caller_id!r} lacks scope for {tool!r}",
            )
        # 2. Schema validation — BEFORE execute.
        ok, reason = InputValidator.validate(service, params)
        if not ok:
            return self._deny(
                caller, tool, params, started_ns,
                reason=f"validation: {reason}",
            )
        # 3. (M2) Approval — sensitive tools require an approval token.
        ok, reason = self.approval_policy.approve(caller, tool)
        if not ok:
            return self._deny(caller, tool, params, started_ns, reason=reason)
        # 4. (M2) Rate limit — per-(caller, tool) window quota.
        if self.rate_limiter is not None:
            ok, reason = self.rate_limiter.check(caller, tool)
            if not ok:
                return self._deny(caller, tool, params, started_ns, reason=reason)
        # 5. (M2) Circuit breaker — per-tool short-circuit when tripped.
        ok, reason = self.circuit_breaker.allow(tool)
        if not ok:
            return self._deny(caller, tool, params, started_ns, reason=reason)
        # 6. Execute. The spy (if any) fires ONLY here — past the gate.
        if self._execute_spy is not None:
            self._execute_spy(tool, params)
        try:
            result = service.execute(params)
        except Exception as exc:
            # Execution raised → record failure for circuit breaker, audit
            # as error, return error result.
            self.circuit_breaker.record_failure(tool)
            latency_ms = _elapsed_ms(started_ns)
            err_result = ServiceResult(
                data={}, error=f"tool execution failed: {exc}",
                schema_version=getattr(service, "schema_version", "v1"),
            )
            self.audit_log.append(AuditRecord(
                caller_id=caller.caller_id, tool=tool,
                args_summary=_summarize(params), outcome="error",
                denial_reason=str(exc)[:200], latency_ms=latency_ms,
                ts=_now_iso(),
            ))
            return EnforcementDecision(
                result=err_result, outcome="error",
                denial_reason=str(exc)[:200], latency_ms=latency_ms,
            )
        latency_ms = _elapsed_ms(started_ns)
        # Record success/failure for the circuit breaker. A ServiceResult
        # with a non-None error counts as a failure (the tool reported it
        # could not fulfill the request) — this is what trips the breaker
        # when a downstream dependency is degraded without raising.
        if result.error:
            self.circuit_breaker.record_failure(tool)
        else:
            self.circuit_breaker.record_success(tool)
        # 7. Audit the successful execution.
        self.audit_log.append(AuditRecord(
            caller_id=caller.caller_id, tool=tool,
            args_summary=_summarize(params),
            outcome="executed" if not result.error else "error",
            denial_reason=result.error or "",
            latency_ms=latency_ms, ts=_now_iso(),
            cost_usd=result.cost_usd,
        ))
        return EnforcementDecision(
            result=result, outcome="executed",
            latency_ms=latency_ms,
        )

    def _deny(
        self,
        caller: Caller,
        tool: str,
        params: dict[str, Any],
        started_ns: int,
        *,
        reason: str,
    ) -> EnforcementDecision:
        """Audit a denial and return a denied ServiceResult.

        Crucially: ``service.execute`` is NOT called on this path. The
        spy (if set) therefore records 0 invocations for denied calls —
        which is exactly what the load-bearing assertion checks.
        """
        latency_ms = _elapsed_ms(started_ns)
        self.audit_log.append(AuditRecord(
            caller_id=caller.caller_id, tool=tool,
            args_summary=_summarize(params), outcome="denied",
            denial_reason=reason, latency_ms=latency_ms, ts=_now_iso(),
        ))
        denied = ServiceResult(
            data={}, error=f"denied: {reason}",
            schema_version="v1",
        )
        return EnforcementDecision(
            result=denied, outcome="denied",
            denial_reason=reason, latency_ms=latency_ms,
        )


# ---------------------------------------------------------------------------
# Helpers.
# ---------------------------------------------------------------------------

def _now_ns() -> int:
    import time as _time
    return _time.perf_counter_ns()


def _elapsed_ms(started_ns: int) -> int:
    import time as _time
    return int((_time.perf_counter_ns() - started_ns) / 1_000_000)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _summarize(params: dict[str, Any], max_chars: int = 200) -> str:
    """Compact one-line summary of params for the audit log."""
    import json as _json
    try:
        s = _json.dumps(params, ensure_ascii=False, sort_keys=True)
    except Exception:
        s = repr(params)
    return s if len(s) <= max_chars else s[: max_chars - 3] + "..."
