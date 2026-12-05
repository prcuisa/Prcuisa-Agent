from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Protocol

from app.agents.registry import AgentProfile
from app.models.types import CallContext, Message, Usage


class RuntimeUnavailable(RuntimeError):
    """The runtime cannot run at all (not installed, misconfigured). Callers may fall back."""


@dataclass(frozen=True)
class AgentRunRequest:
    ctx: CallContext
    agent: AgentProfile
    user_message: str
    history: tuple[Message, ...] = ()
    max_tokens: int = 4096
    json_schema: dict | None = None


@dataclass
class AgentRunResult:
    text: str
    runtime: str
    model_id: str | None
    usage: Usage
    cost_usd: Decimal
    duration_ms: int
    completed: bool
    error: str | None = None
    refused: bool = False
    warnings: list[str] = field(default_factory=list)


class AgentRuntime(Protocol):
    name: str

    async def run(self, req: AgentRunRequest) -> AgentRunResult: ...
