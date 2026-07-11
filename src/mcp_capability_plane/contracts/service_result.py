"""ServiceResult — standardized output from every capability service."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass
class ServiceResult:
    """Standardized output from every capability service.

    E5: cost_usd is the per-call cost record. E↔C coupling is loose:
    if C's gateway is in the call path, C reads cost_usd per tool call.
    """

    data: dict[str, Any] = field(default_factory=dict)
    tokens_used: int = 0
    model_tier: int = 1
    model_name: str = ""
    duration_ms: int = 0
    quality_score: float = 1.0
    cost_usd: float = 0.0
    schema_version: str = "v1"
    error: Optional[str] = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "data": self.data,
            "tokens_used": self.tokens_used,
            "model_tier": self.model_tier,
            "model_name": self.model_name,
            "duration_ms": self.duration_ms,
            "quality_score": self.quality_score,
            "cost_usd": round(self.cost_usd, 6),
            "schema_version": self.schema_version,
            "error": self.error,
        }
