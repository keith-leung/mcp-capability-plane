"""Mock HTTP server for E2.

Implements the dictionary-then-search endpoints abstracted from the Java spec.
Domain names are generic (travel / dining / mobility / general) — no real
domains/endpoints from the Java spec are leaked.
"""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any
from urllib.parse import parse_qs


def _parse_query(path: str) -> dict[str, str]:
    if "?" not in path:
        return {}
    raw = path.split("?", 1)[1]
    parsed = parse_qs(raw, keep_blank_values=True)
    return {k: v[-1] if v else "" for k, v in parsed.items()}


_DICTIONARY: dict[str, Any] = {
    "domains": {
        "dining": [
            {"id": 101, "tagName": " cozy-cafe", "category": "cuisine"},
            {"id": 102, "tagName": "fine-dining", "category": "cuisine"},
            {"id": 103, "tagName": "street-food", "category": "cuisine"},
        ],
        "travel": [
            {"id": 201, "tagName": "budget-stay", "category": "price"},
            {"id": 202, "tagName": "family-suite", "category": "room_type"},
            {"id": 203, "tagName": "pet-friendly", "category": "feature"},
        ],
        "mobility": [
            {"id": 301, "tagName": "fast-charge", "category": "feature"},
            {"id": 302, "tagName": "off-peak", "category": "price"},
        ],
    },
    "totalTags": 8,
    "domainCount": 3,
}

_SEARCH_ITEMS: dict[int, dict[str, Any]] = {
    101: {"id": 101, "name": "Bean & Leaf Cafe", "domain": "dining", "rating": 4.6},
    102: {"id": 102, "name": "The Gilded Fork", "domain": "dining", "rating": 4.8},
    103: {"id": 103, "name": "Night Market Stall", "domain": "dining", "rating": 4.2},
    201: {"id": 201, "name": "Value Inn Downtown", "domain": "travel", "rating": 4.0},
    202: {"id": 202, "name": "Family Suites Hotel", "domain": "travel", "rating": 4.5},
    203: {"id": 203, "name": "Paws & Stay", "domain": "travel", "rating": 4.3},
    301: {"id": 301, "name": "TurboCharge Station", "domain": "mobility", "rating": 4.7},
    302: {"id": 302, "name": "EcoFuel Depot", "domain": "mobility", "rating": 4.1},
}


class _Handler(BaseHTTPRequestHandler):
    server_version = "mcp-capability-plane-mock/0.1"

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def _json(self, payload: dict[str, Any], status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        params = _parse_query(self.path)
        if self.path.startswith("/dictionary"):
            domain = params.get("domain", "")
            if domain:
                filtered = {domain: _DICTIONARY["domains"].get(domain, [])}
                payload = {"domains": filtered, "totalTags": sum(len(v) for v in filtered.values()), "domainCount": len(filtered)}
            else:
                payload = _DICTIONARY
            return self._json(payload)

        if self.path.startswith("/search"):
            ids_raw = params.get("ids", "")
            limit = int(params.get("limit", "10"))
            id_values = [int(x) for x in ids_raw.split(",") if x.strip().isdigit()]
            items = [_SEARCH_ITEMS[i] for i in id_values if i in _SEARCH_ITEMS][:limit]
            facets: dict[str, int] = {}
            for it in items:
                facets[it["domain"]] = facets.get(it["domain"], 0) + 1
            return self._json({"items": items, "total": len(items), "facets": facets})

        if self.path == "/health":
            return self._json({"status": "ok"})

        self._json({"error": "not_found"}, status=404)


def create_server(host: str = "127.0.0.1", port: int = 8765) -> HTTPServer:
    server = HTTPServer((host, port), _Handler)
    return server
