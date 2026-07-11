#!/usr/bin/env python3
"""Standalone runner for the OpenAI Agents SDK consumer."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from mcp_capability_plane.consumers.openai_consumer import main

if __name__ == "__main__":
    main()
