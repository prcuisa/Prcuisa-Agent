"""Provider-neutral request/response types for the model router."""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal
from uuid import UUID

Tier = Literal["lightweight", "default", "strong"]
TIER_ORDER: tuple[Tier, ...] = ("strong", "default", "lightweight")


@dataclass(frozen=True)
class Message:
    role: Literal["user", "assistant"]
    content: str


@dataclass(frozen=True)
class CallContext:
    """Who is spending: every model call is attributed to an organization and usually an agent/task/run."""
    organization_id: UUID
    agent_id: UUID | None = None
    task_id: UUID | None = None
    run_id: UUID | None = None
    request_id: str | None = None
    agent_slug: str | None = None


@dataclass(frozen=True)
class ModelRequest:
    tier: Tier
    system: str
    messages: tuple[Message, ...]
    max_tokens: int = 4096
    model_id_override: str | None = None     # per-agent override from the registry
    allow_tier_fallback: bool = True         # may step down a tier when the model is unavailable
    json_schema: dict | None = None          # structured output (output_config.format); validated by the caller


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0


@dataclass(frozen=True)
class ProviderResponse:
    text: str
    usage: Usage
    model_id: str                # model that actually served the request
    stop_reason: str | None
    refusal_category: str | None = None


@dataclass
class ModelResult:
    text: str
    model_id: str
    tier: Tier
    usage: Usage
    cost_usd: Decimal
    duration_ms: int
    attempts: int
    stop_reason: str | None
    refused: bool = False
    refusal_category: str | None = None
    fallback_from: str | None = None
    warnings: list[str] = field(default_factory=list)
