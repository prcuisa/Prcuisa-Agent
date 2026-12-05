"""Deterministic provider for tests and offline end-to-end scenarios. Never selected in production."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from app.models.providers.base import ProviderError
from app.models.types import Message, ProviderResponse, Usage

Responder = Callable[[str, str, tuple[Message, ...]], "str | ProviderError | ProviderResponse"]


@dataclass
class ScriptedProvider:
    responder: Responder
    name: str = "scripted"
    calls: list[dict] = field(default_factory=list)

    async def complete(self, *, model_id, system, messages, max_tokens, effort, json_schema=None) -> ProviderResponse:
        self.calls.append({"model_id": model_id, "system": system, "messages": messages,
                           "max_tokens": max_tokens, "effort": effort, "json_schema": json_schema})
        out = self.responder(model_id, system, messages)
        if isinstance(out, ProviderError):
            raise out
        if isinstance(out, ProviderResponse):
            return out
        in_tok = sum(len(m.content) for m in messages) // 4 + len(system) // 4
        return ProviderResponse(text=out, usage=Usage(input_tokens=in_tok, output_tokens=len(out) // 4 + 1),
                                model_id=model_id, stop_reason="end_turn")
