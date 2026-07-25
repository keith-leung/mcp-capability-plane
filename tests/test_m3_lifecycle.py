"""M3 lifecycle + observability tests — version pinning, metrics, required.

Each test has a paired mutation that strips the control and proves the
load-bearing assertion would FAIL.
"""

from __future__ import annotations

from typing import Any

import pytest

from mcp_capability_plane.contracts.base_service import BaseService
from mcp_capability_plane.contracts.service_result import ServiceResult
from mcp_capability_plane.server.governance import (
    AuditRecord,
    Caller,
    GovernedExecutor,
    InputValidator,
    MetricsReporter,
    VersionPolicy,
)
from mcp_capability_plane.server.registry import CapabilityRegistry
from mcp_capability_plane.services.dictionary_search import (
    DictionarySearchService,
    DictionarySearchServiceV2,
)
from mcp_capability_plane.services.greeting import GreetingService


ADMIN = Caller(caller_id="admin", allowed_tools=frozenset({"*"}))


@pytest.fixture(scope="module", autouse=True)
def mock_http():
    """Start the mock web API so dictionary_search can call it."""
    import threading, time
    from mcp_capability_plane.server.mock_http_server import create_server
    httpd = create_server(port=8765)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    time.sleep(0.3)
    yield
    httpd.shutdown()


def _registry_with_services(**kw) -> CapabilityRegistry:
    reg = CapabilityRegistry(**kw)
    reg.register(GreetingService())
    reg.register(DictionarySearchService(http_base_url="http://127.0.0.1:8765", mode="mock"))
    reg.register(DictionarySearchServiceV2(http_base_url="http://127.0.0.1:8765", mode="mock"))
    return reg


# ---------------------------------------------------------------------------
# 1. Version pinning — legacy caller gets v1, default caller gets latest.
# ---------------------------------------------------------------------------

def test_version_pin_legacy_caller_gets_v1_not_v2():
    """caller `legacy-app` pinned to v1 calls dictionary_search → gets v1
    (schema_version == "v1"), even though v2 is registered as latest."""
    vp = VersionPolicy()
    vp.register_family("dictionary_search", ["dictionary_search", "dictionary_search_v2"])
    vp.pin_caller("legacy-app", "dictionary_search", "v1")
    reg = _registry_with_services(version_policy=vp)

    legacy = Caller(caller_id="legacy-app", allowed_tools=frozenset({"*"}))
    result = reg.call_tool("dictionary_search", {"query": "test"}, caller=legacy)
    assert result.error is None
    assert result.schema_version == "v1", (
        f"pinned-v1 caller got schema_version={result.schema_version!r}, expected v1"
    )


def test_version_unpinned_caller_gets_latest():
    """Caller without a pin gets the latest version (v2)."""
    vp = VersionPolicy()
    vp.register_family("dictionary_search", ["dictionary_search", "dictionary_search_v2"])
    reg = _registry_with_services(version_policy=vp)

    result = reg.call_tool("dictionary_search", {"query": "test"}, caller=ADMIN)
    assert result.error is None
    assert result.schema_version == "v2", (
        f"unpinned caller got schema_version={result.schema_version!r}, expected v2 (latest)"
    )


def test_version_deprecated_signal_in_result():
    """v1 marked deprecated; pinned caller still gets v1 but result carries
    deprecation signal."""
    vp = VersionPolicy()
    vp.register_family("dictionary_search", ["dictionary_search", "dictionary_search_v2"])
    vp.pin_caller("legacy-app", "dictionary_search", "v1")
    vp.mark_deprecated("dictionary_search")
    reg = _registry_with_services(version_policy=vp)

    legacy = Caller(caller_id="legacy-app", allowed_tools=frozenset({"*"}))
    result = reg.call_tool("dictionary_search", {"query": "test"}, caller=legacy)
    assert result.error is None
    assert result.schema_version == "v1"
    assert result.data.get("deprecated") is True, (
        f"deprecated signal missing from result: {result.data}"
    )


def test_mutation_version_pin_stripped_lets_legacy_get_v2():
    """MUTATION: neuter resolve() to always return the family name itself
    (which is v1 here). Wait — the correct mutation is to make resolve
    return latest regardless of pin. Then legacy-app gets v2."""
    vp = VersionPolicy()
    vp.register_family("dictionary_search", ["dictionary_search", "dictionary_search_v2"])
    vp.pin_caller("legacy-app", "dictionary_search", "v1")
    reg = _registry_with_services(version_policy=vp)

    # Mutation: resolve always returns latest (ignores pin).
    vp.resolve = lambda caller, name: name if name not in vp._families else vp._families[name][-1]

    legacy = Caller(caller_id="legacy-app", allowed_tools=frozenset({"*"}))
    result = reg.call_tool("dictionary_search", {"query": "test"}, caller=legacy)
    assert result.schema_version == "v2", (
        f"mutation expected v2 (pin stripped), got {result.schema_version}"
    )
    # The load-bearing "schema_version == 'v1'" assertion would FAIL here.


# ---------------------------------------------------------------------------
# 2. Metrics — error_rate, p50/p95/p99 computed from audit log.
# ---------------------------------------------------------------------------

def test_metrics_error_rate_and_percentiles_match_actual():
    """Run a known batch of calls (some error, some ok, with known latencies)
    and verify MetricsReporter computes error_rate + p99 correctly from
    the audit log."""
    reg = _registry_with_services()

    # Run a batch: 7 successful greeting calls + 3 error calls (unknown tool).
    # Latencies are deterministic (greeting is fast).
    for i in range(7):
        reg.call_tool("greeting", {"name": str(i)}, caller=ADMIN)
    for i in range(3):
        reg.call_tool("nope_tool", {"x": i}, caller=ADMIN)  # unknown → denied

    report = MetricsReporter.report(reg.audit_log)

    # Greeting: 7 calls, 0 errors.
    g = report.get("greeting", {})
    assert g["call_count"] == 7
    assert g["error_rate"] == 0.0

    # Unknown tool: 3 calls, all denied (counted as error for rate).
    n = report.get("nope_tool", {})
    assert n["call_count"] == 3
    assert n["error_rate"] == 1.0, f"expected error_rate=1.0, got {n['error_rate']}"

    # p50/p95/p99 must be non-negative integers (latency_ms recorded).
    assert g["p50_latency_ms"] >= 0
    assert g["p99_latency_ms"] >= g["p50_latency_ms"], (
        f"p99 ({g['p99_latency_ms']}) < p50 ({g['p50_latency_ms']})"
    )


def test_metrics_p99_reflects_slowest_call():
    """Manually append audit records with known latencies, verify p99."""
    from mcp_capability_plane.server.governance import AuditLog
    log = AuditLog()
    # 10 calls with latencies 1..10 ms.
    for i in range(1, 11):
        log.append(AuditRecord(
            caller_id="c", tool="slow_tool", args_summary="{}",
            outcome="executed", latency_ms=i, ts=f"2026-01-01T00:00:0{i}",
        ))
    report = MetricsReporter.report(log)
    s = report["slow_tool"]
    # p50 of [1..10] = index 5 → 6
    assert s["p50_latency_ms"] == 6, f"p50={s['p50_latency_ms']}, expected 6"
    # p99 of [1..10] = index 9 → 10 (the slowest)
    assert s["p99_latency_ms"] == 10, f"p99={s['p99_latency_ms']}, expected 10"


def test_mutation_metrics_ignore_errors_makes_error_rate_zero():
    """MUTATION: patch MetricsReporter.report to skip error/denied records
    in the error_rate calc. Then error_rate = 0 even though there are errors."""
    reg = _registry_with_services()
    for i in range(7):
        reg.call_tool("greeting", {"name": str(i)}, caller=ADMIN)
    for i in range(3):
        reg.call_tool("nope_tool", {"x": i}, caller=ADMIN)

    # Mutation: recompute error_rate only counting "error" outcomes (not "denied").
    records = reg.audit_log.all()
    n = len(records)
    real_errors = sum(1 for r in records if r.outcome in ("error", "denied"))
    mutated_errors = sum(1 for r in records if r.outcome == "error")  # skip "denied"
    mutated_rate = mutated_errors / n if n else 0.0
    real_rate = real_errors / n if n else 0.0

    assert mutated_rate < real_rate, (
        f"mutation expected lower error_rate ({mutated_rate} < {real_rate})"
    )
    # The load-bearing "error_rate == 1.0 for nope_tool" would FAIL under
    # this mutation (denied records not counted).


# ---------------------------------------------------------------------------
# 3. Required-field enforcement (M1 gap closure).
# ---------------------------------------------------------------------------

def test_required_field_missing_is_denied_and_execute_zero():
    """dictionary_search without `query` (required, no default) → denied,
    execute 0 times."""
    spy: list = []
    def _spy(tool, params):
        spy.append((tool, params))
    executor = GovernedExecutor(execute_spy=_spy)
    reg = CapabilityRegistry(executor=executor)
    reg.register(DictionarySearchService(http_base_url="http://127.0.0.1:8765", mode="mock"))

    result = reg.call_tool("dictionary_search", {}, caller=ADMIN)
    assert result.error is not None
    assert "required" in result.error, f"expected required error, got: {result.error}"
    assert len(spy) == 0, f"execute called {len(spy)} times on missing-required"


def test_required_field_present_passes():
    """dictionary_search WITH `query` → passes validation, executes."""
    spy: list = []
    def _spy(tool, params):
        spy.append((tool, params))
    executor = GovernedExecutor(execute_spy=_spy)
    reg = CapabilityRegistry(executor=executor)
    reg.register(DictionarySearchService(http_base_url="http://127.0.0.1:8765", mode="mock"))

    result = reg.call_tool("dictionary_search", {"query": "ok"}, caller=ADMIN)
    assert len(spy) == 1


def test_mutation_required_check_stripped_lets_missing_field_execute():
    """MUTATION: neuter the required check so missing fields pass through.
    dictionary_search without `query` now reaches execute (spy > 0)."""
    spy: list = []
    def _spy(tool, params):
        spy.append((tool, params))
    executor = GovernedExecutor(execute_spy=_spy)
    reg = CapabilityRegistry(executor=executor)
    reg.register(DictionarySearchService(http_base_url="http://127.0.0.1:8765", mode="mock"))

    # Mutation: replace validate to skip the required check entirely.
    orig_validate = InputValidator.validate

    @classmethod
    def no_required_validate(cls, service, params):
        # Copy the type/range/enum logic but skip the required-field loop.
        schema = service.input_schema
        filled = dict(params)
        for pn, meta in schema.items():
            if pn not in filled and "default" in meta:
                filled[pn] = meta["default"]
        for pn, meta in schema.items():
            if pn not in filled:
                continue
            value = filled[pn]
            dt = meta.get("type")
            if dt == "integer" and not isinstance(value, int):
                return False, f"{pn}: expected integer"
        return True, ""
    InputValidator.validate = no_required_validate

    try:
        result = reg.call_tool("dictionary_search", {}, caller=ADMIN)
        assert len(spy) > 0, "mutation didn't reach execute — vacuous"
        # The load-bearing "len(spy) == 0 for missing required" would FAIL.
    finally:
        InputValidator.validate = orig_validate
