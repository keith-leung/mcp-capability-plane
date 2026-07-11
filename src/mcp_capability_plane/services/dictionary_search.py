"""Dictionary-then-search service (E2 — MCP-wraps-a-real-web-API).

Abstracted from the Java spec's tag-dictionary SPI pattern.
The agent never sees HTTP: it calls the MCP tool, which calls the mock
web API, parses the result, and returns a ServiceResult.

Pattern:
1. GET /dictionary  → fetch tag IDs by intent
2. GET /search?ids=... → search by IDs (ID match, no LIKE)
"""

from __future__ import annotations

import re
import time
from typing import Any

import httpx

from mcp_capability_plane.contracts.base_service import BaseService
from mcp_capability_plane.contracts.service_result import ServiceResult


class DictionarySearchService(BaseService):
    """E2: wraps a live web API via dictionary-then-search.

    schema_version = v1 (deprecated but still callable — E4).
    """

    name = "dictionary_search"
    description = (
        "Abstracted dictionary-then-search capability. "
        "First fetches a dictionary of valid IDs by intent, "
        "then searches by exact ID match (no LIKE). "
        "Agent never sees the underlying HTTP."
    )
    schema_version = "v1"

    def __init__(self, http_base_url: str, timeout: float = 10.0) -> None:
        self._http_base_url = http_base_url.rstrip("/")
        self._timeout = timeout

    @property
    def input_schema(self) -> dict[str, Any]:
        return {
            "query": {
                "type": "string",
                "description": "Natural-language search query / intent.",
            },
            "domain": {
                "type": "string",
                "description": "Abstract domain hint (e.g. travel, dining, mobility).",
                "default": "general",
            },
            "limit": {
                "type": "integer",
                "description": "Max results to return.",
                "default": 10,
                "minimum": 1,
                "maximum": 50,
            },
        }

    def execute(self, params: dict[str, Any]) -> ServiceResult:
        started = time.perf_counter()
        error_msg: str | None = None
        data: dict[str, Any] = {}
        tokens = 0
        model_tier = 1
        model_name = "mock-transport"

        try:
            query = str(params.get("query", "")).strip()
            domain = str(params.get("domain", "general")).strip().lower()
            limit = int(params.get("limit", 10))

            # Regex is allowed for structural parsing of URLs/IDs only.
            domain_slug = re.sub(r"[^a-z0-9]+", "-", domain).strip("-") or "general"

            with httpx.Client(timeout=self._timeout) as client:
                dict_url = f"{self._http_base_url}/dictionary"
                dict_resp = client.get(dict_url, params={"domain": domain_slug})
                dict_resp.raise_for_status()
                dictionary = dict_resp.json()

                candidates = self._select_candidates(dictionary, query)
                if not candidates:
                    data = {"items": [], "total": 0, "domain": domain_slug}
                else:
                    ids = ",".join(str(c["id"]) for c in candidates[: min(limit, len(candidates))])
                    search_url = f"{self._http_base_url}/search"
                    search_resp = client.get(search_url, params={"ids": ids, "limit": limit})
                    search_resp.raise_for_status()
                    payload = search_resp.json()
                    data = {
                        "items": payload.get("items", []),
                        "total": payload.get("total", 0),
                        "domain": domain_slug,
                        "query": query,
                    }

        except Exception as exc:  # pragma: no cover — defensive guard
            error_msg = f"web-api call failed: {exc}"
            data = {}

        duration_ms = int((time.perf_counter() - started) * 1000)
        return ServiceResult(
            data=data,
            tokens_used=tokens,
            model_tier=model_tier,
            model_name=model_name,
            duration_ms=duration_ms,
            schema_version=self.schema_version,
            error=error_msg,
        )

    @staticmethod
    def _select_candidates(dictionary: dict[str, Any], query: str) -> list[dict[str, Any]]:
        """Select candidate IDs from dictionary.

        NOTE: in real flows, intent matching would call an LLM.
        Here we keep the demo deterministic by selecting all candidates
        for the matched domain; the HTTP round-trip is the point.
        """
        candidates: list[dict[str, Any]] = []
        q = query.lower()
        for domain, tags in dictionary.get("domains", {}).items():
            if domain in q or q in domain or q in "general":
                candidates.extend(tags)
        return candidates


class DictionarySearchServiceV2(BaseService):
    """E4: v2 tool — new output shape, v1 still callable."""

    name = "dictionary_search_v2"
    description = (
        "Version 2 of dictionary-then-search. Returns enriched results "
        "with category facets and confidence scores. v1 remains available."
    )
    schema_version = "v2"

    def __init__(self, http_base_url: str, timeout: float = 10.0) -> None:
        self._http_base_url = http_base_url.rstrip("/")
        self._timeout = timeout

    @property
    def input_schema(self) -> dict[str, Any]:
        return {
            "query": {"type": "string"},
            "domain": {"type": "string", "default": "general"},
            "limit": {"type": "integer", "default": 10, "minimum": 1, "maximum": 50},
            "include_facets": {
                "type": "boolean",
                "description": "Include category facet counts in the response.",
                "default": True,
            },
        }

    def execute(self, params: dict[str, Any]) -> ServiceResult:
        started = time.perf_counter()
        error_msg: str | None = None
        data: dict[str, Any] = {}
        tokens = 0
        model_tier = 1
        model_name = "mock-transport"

        try:
            query = str(params.get("query", "")).strip()
            domain = str(params.get("domain", "general")).strip().lower()
            limit = int(params.get("limit", 10))
            include_facets = bool(params.get("include_facets", True))

            domain_slug = re.sub(r"[^a-z0-9]+", "-", domain).strip("-") or "general"

            with httpx.Client(timeout=self._timeout) as client:
                dict_url = f"{self._http_base_url}/dictionary"
                dict_resp = client.get(dict_url, params={"domain": domain_slug})
                dict_resp.raise_for_status()
                dictionary = dict_resp.json()

                candidates = DictionarySearchService._select_candidates(dictionary, query)
                if not candidates:
                    data = {
                        "items": [],
                        "total": 0,
                        "domain": domain_slug,
                        "facets": {},
                        "query": query,
                        "schema_version": "v2",
                    }
                else:
                    ids = ",".join(str(c["id"]) for c in candidates[: min(limit, len(candidates))])
                    search_url = f"{self._http_base_url}/search"
                    search_resp = client.get(
                        search_url,
                        params={"ids": ids, "limit": limit, "include_facets": str(include_facets).lower()},
                    )
                    search_resp.raise_for_status()
                    payload = search_resp.json()
                    data = {
                        "items": payload.get("items", []),
                        "total": payload.get("total", 0),
                        "domain": domain_slug,
                        "facets": payload.get("facets", {}) if include_facets else {},
                        "query": query,
                        "schema_version": "v2",
                    }

        except Exception as exc:
            error_msg = f"web-api call failed: {exc}"
            data = {"schema_version": "v2", "error": True}

        duration_ms = int((time.perf_counter() - started) * 1000)
        return ServiceResult(
            data=data,
            tokens_used=tokens,
            model_tier=model_tier,
            model_name=model_name,
            duration_ms=duration_ms,
            schema_version=self.schema_version,
            error=error_msg,
        )
