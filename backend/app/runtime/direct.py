"""DirectClaudeRuntime: a single routed model call, no tools. Always available when the API key is set;
used for agents without Hermes toolsets and as the fallback when Hermes cannot run."""
from __future__ import annotations

from app.models.router import ModelRouter
from app.models.types import Message, ModelRequest
from app.runtime.base import AgentRunRequest, AgentRunResult


class DirectClaudeRuntime:
    name = "direct"

    def __init__(self, router: ModelRouter):
        self._router = router

    async def run(self, req: AgentRunRequest) -> AgentRunResult:
        a = req.agent
        r = await self._router.complete(
            req.ctx,
            ModelRequest(tier=a.tier, system=a.system_prompt,
                         messages=(*req.history, Message("user", req.user_message)),
                         max_tokens=req.max_tokens, model_id_override=a.model_id_override,
                         json_schema=req.json_schema),
            agent_budget=a.budget)
        text = r.text if not r.refused else (
            "I can't help with that request." + (f" (declined: {r.refusal_category})" if r.refusal_category else ""))
        return AgentRunResult(text=text, runtime=self.name, model_id=r.model_id, usage=r.usage, cost_usd=r.cost_usd,
                              duration_ms=r.duration_ms, completed=not r.refused, refused=r.refused,
                              warnings=r.warnings)
