"""Config loader.

Rule: NO env-var mode switching. mode comes from the YAML config file.
Runner selects config by path/flag, not by env var.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml


@dataclass(frozen=True)
class ProviderConfig:
    base_url: str
    api_key: str
    tiers: dict[str, dict[str, str]]


@dataclass(frozen=True)
class JudgeConfig:
    provider: str
    tier: str


@dataclass(frozen=True)
class WebApiConfig:
    mock_server_url: str
    timeout_seconds: int


@dataclass(frozen=True)
class AppConfig:
    mode: str  # "real" | "mock"
    default_provider: str
    providers: dict[str, ProviderConfig]
    judge: JudgeConfig
    web_api: WebApiConfig


def _provider(d: dict[str, Any]) -> ProviderConfig:
    return ProviderConfig(
        base_url=d["base_url"],
        api_key=d["api_key"],
        tiers=d.get("tiers", {}),
    )


def _judge(d: dict[str, Any]) -> JudgeConfig:
    return JudgeConfig(provider=d["provider"], tier=d["tier"])


def _web_api(d: dict[str, Any]) -> WebApiConfig:
    return WebApiConfig(
        mock_server_url=d["mock_server_url"],
        timeout_seconds=int(d.get("timeout_seconds", 10)),
    )


def load_config(path: str | os.PathLike[str] = "config.yaml") -> AppConfig:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"Config file not found: {p}")
    with p.open("r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    return AppConfig(
        mode=str(raw.get("mode", "real")),
        default_provider=str(raw.get("default_provider", "minimax")),
        providers={k: _provider(v) for k, v in raw.get("providers", {}).items()},
        judge=_judge(raw.get("judge", {"provider": "minimax", "tier": "medium"})),
        web_api=_web_api(raw.get("web_api", {"mock_server_url": "http://127.0.0.1:8765", "timeout_seconds": 10})),
    )
