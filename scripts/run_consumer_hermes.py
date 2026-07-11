#!/usr/bin/env python3
"""Standalone runner for the Hermes-skill adapter.

Demonstrates E3: cross-framework consumption via an MCP client wrapper.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from mcp_capability_plane.adapters.hermes_skill.scripts.call_mcp_tool import main


if __name__ == "__main__":
    sys.argv = [
        "call_mcp_tool.py",
        "--server-cmd",
        "python -m mcp_capability_plane.server.serve",
        "--tool",
        "dictionary_search",
        "--params",
        json.dumps({"query": "cozy dining", "domain": "dining", "limit": 5}),
    ]
    raise SystemExit(main())
