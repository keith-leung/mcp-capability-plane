"""Dictionary-then-search service (E2 — MCP-wraps-a-real-web-API).

Abstracted from the Java spec's tag-dictionary SPI pattern.
The agent never sees HTTP: it calls the MCP tool, which calls the mock
web API, parses the result, and returns a ServiceResult.

Pattern:
1. GET /dictionary  → fetch tag IDs by intent
2. GET /search?ids=... → search by IDs (ID match, no LIKE)
"""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any

import httpx
from openai import OpenAI

from mcp_capability_plane.config import load_config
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

    def __init__(self, http_base_url: str, timeout: float = 10.0, mode: str = "mock") -> None:
        self._http_base_url = http_base_url.rstrip("/")
        self._timeout = timeout
        self._mode = mode
        self._llm_client: AsyncOpenAI | None = None
        if self._mode == "real":
            # Lazy-init LLM client on first use to keep import-time side effects low.
            self._llm_client = None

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

                # Intent matching: in `real` mode, delegate candidate selection to
                # the LLM. In `mock` mode, fall back to deterministic domain
                # matching so CI stays deterministic.
                if self._mode == "real":
                    candidates = self._llm_intent_match(dictionary, query)
                else:
                    candidates = self._deterministic_select(dictionary, query)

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
    def _deterministic_select(dictionary: dict[str, Any], query: str) -> list[dict[str, Any]]:
        """Deterministic fallback: select candidates by domain string match.

        This is NOT intent matching. It only matches when the domain string
        appears in the query (or the query is "general"). Used in `mock` mode
        and as a fallback when LLM intent matching fails.
        """
        candidates: list[dict[str, Any]] = []
        q = query.lower()
        for domain, tags in dictionary.get("domains", {}).items():
            if domain in q or q in domain or q in "general":
                candidates.extend(tags)
        return candidates

    @staticmethod
    def _llm_intent_match(
        dictionary: dict[str, Any],
        query: str,
        mode: str = "mock",
    ) -> list[dict[str, Any]]:
        """LLM-based intent matching.

        Gives the LLM the user query plus the available tag names, and asks
        it to return the most relevant tag IDs. This is INTENT matching, not
        keyword matching: the LLM understands semantics, synonyms, and context.

        Falls back to deterministic selection if the LLM call fails or returns
        an unparseable response.
        """
        if mode != "real":
            return DictionarySearchService._deterministic_select(dictionary, query)

        try:
            # Flatten tag names for the prompt: keep domain context so the LLM
            # can reason about intent, but only expose tag names (no real-domain
            # leakage from the Java spec).
            tag_index: list[dict[str, Any]] = []
            for domain, tags in dictionary.get("domains", {}).items():
                for tag in tags:
                    tag_index.append({
                        "id": tag["id"],
                        "tagName": tag.get("tagName", ""),
                        "category": tag.get("category", ""),
                        "domain": domain,
                    })

            prompt = (
                "You are an intent-matching assistant. Given a user query and a list "
                "of candidate tags, return the IDs of the tags that best match the "
                "user's intent. Return ONLY a JSON array of integers, e.g. [101, 102]. "
                "If none match, return [].\n\n"
                f"User query: {query}\n\n"
                f"Candidate tags:\n{json.dumps(tag_index, ensure_ascii=False)}\n\n"
                "Relevant tag IDs:"
            )

            # Lazy-build the LLM client from config to keep import-time side
            # effects low and avoid coupling to a global config singleton.
            client, model_name = DictionarySearchService._build_llm_client()
            response = client.chat.completions.create(
                model=model_name,
                messages=[{"role": "user", "content": prompt}],
                temperature=0.0,
                max_tokens=64,
            )
            text = response.choices[0].message.content or "[]"

            # Extract the first JSON array from the response.
            match = re.search(r"\[.*?\]", text, re.DOTALL)
            if not match:
                return DictionarySearchService._deterministic_select(dictionary, query)

            ids = json.loads(match.group(0))
            if not isinstance(ids, list):
                return DictionarySearchService._deterministic_select(dictionary, query)

            # Map IDs back to full tag records.
            id_set = {int(x) for x in ids if isinstance(x, (int, str)) and str(x).isdigit()}
            all_tags: list[dict[str, Any]] = []
            for tags in dictionary.get("domains", {}).values():
                all_tags.extend(tags)
            return [t for t in all_tags if t.get("id") in id_set]

        except Exception:
            # Any LLM failure falls back to deterministic so the tool never breaks.
            return DictionarySearchService._deterministic_select(dictionary, query)

    @staticmethod
    def _build_llm_client() -> tuple[OpenAI, str]:
        """Build an OpenAI client and return the configured model name.

        Reads config.yaml directly to avoid coupling the service to a global
        config singleton. This keeps the service testable in isolation.
        """
        cfg = load_config()
        provider = cfg.providers["minimax"]
        client = OpenAI(base_url=provider.base_url, api_key=provider.api_key)
        # Intent matching is a routing step; use the low-tier model.
        model_name = provider.tiers.get("low", {}).get("model", "MiniMax-M2.7-highspeed")
        return client, model_name


class DictionarySearchServiceV2(BaseService):
    """E4: v2 tool — new output shape, v1 still callable."""

    name = "dictionary_search_v2"
    description = (
        "Version 2 of dictionary-then-search. Returns enriched results "
        "with category facets and confidence scores. v1 remains available."
    )
    schema_version = "v2"

    def __init__(self, http_base_url: str, timeout: float = 10.0, mode: str = "mock") -> None:
        self._http_base_url = http_base_url.rstrip("/")
        self._timeout = timeout
        self._mode = mode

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

                # Reuse the same intent-matching logic as v1.
                if self._mode == "real":
                    candidates = DictionarySearchService._llm_intent_match(
                        dictionary,
                        query,
                        mode=self._mode,
                    )
                else:
                    candidates = DictionarySearchService._deterministic_select(dictionary, query)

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
