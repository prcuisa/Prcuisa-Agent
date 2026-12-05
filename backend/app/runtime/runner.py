"""AgentRunner: executes one agent turn with every guard rail applied, in this order:

registry lookup -> paused/disabled check -> daily run limit -> session history -> runtime selection ->
run record -> runtime (Hermes, falling back to Direct if Hermes cannot run) -> persist conversation ->
audit event. Budgets are enforced inside the runtimes (router / Hermes pre-run reservation).
"""
from __future__ import annotations

import time
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Literal
from uuid import UUID

from app.agents.registry import AgentProfile, AgentRegistry
from app.core.logging import get_logger
from app.models.budget import BudgetExceeded, period_starts
from app.models.router import ModelCallFailed
from app.models.types import CallContext, Usage
from app.repositories.audit import AuditEvent, AuditSink
from app.repositories.runs import RunRepository
from app.repositories.sessions import SessionRepository
from app.runtime.base import AgentRunRequest, AgentRunResult, AgentRuntime

log = get_logger("agent_runner")
RuntimeMode = Literal["auto", "direct", "hermes"]


class RunLimitExceeded(Exception):
    pass


@dataclass(frozen=True)
class TurnInput:
    organization_id: UUID
    agent_slug: str
    user_message: str
    session_id: UUID | None = None          # conversation to continue (and persist into)
    task_id: UUID | None = None
    request_id: str | None = None
    actor_user_id: UUID | None = None
    max_tokens: int = 4096
    json_schema: dict | None = None         # structured output: forces the direct runtime (Hermes cannot enforce it)
    persist: bool = True                    # False: caller writes the human-facing exchange to the session itself


class AgentRunner:
    def __init__(self, *, registry: AgentRegistry, sessions: SessionRepository, runs: RunRepository,
                 audit: AuditSink, direct: AgentRuntime, hermes: AgentRuntime | None, tz: str,
                 mode: RuntimeMode = "auto", history_limit: int = 20):
        self._registry, self._sessions, self._runs, self._audit = registry, sessions, runs, audit
        self._direct, self._hermes = direct, hermes
        self._tz, self._mode, self._history_limit = tz, mode, history_limit

    def select_runtime(self, agent: AgentProfile) -> AgentRuntime:
        if self._mode == "direct" or self._hermes is None:
            return self._direct
        if not getattr(self._hermes, "can_serve", lambda a: True)(agent):
            return self._direct          # model on a non-Anthropic provider (ADR-018)
        if self._mode == "hermes":
            return self._hermes
        # auto: Hermes only when the agent actually has tools available to it.
        effective = getattr(self._hermes, "effective_toolsets", lambda t: list(t))(agent.hermes_toolsets)
        return self._hermes if effective else self._direct

    async def run_turn(self, t: TurnInput) -> AgentRunResult:
        agent = await self._registry.get(t.organization_id, t.agent_slug)
        base_event = dict(organization_id=t.organization_id, agent_id=agent.id, task_id=t.task_id,
                          target_type="agent", target_id=agent.slug)
        try:
            agent.ensure_runnable()
            day, _ = period_starts(self._tz)
            if await self._runs.count_since(agent.id, day) >= agent.daily_run_limit:
                raise RunLimitExceeded(f"{agent.slug} reached its daily run limit ({agent.daily_run_limit})")
        except Exception as exc:
            await self._audit.write(AuditEvent(actor_type="system", action="agent.run", result="denied",
                                               detail={"reason": str(exc)}, **base_event))
            raise

        history = await self._sessions.history(agent.id, t.session_id, limit=self._history_limit) if t.session_id else ()
        runtime = self._direct if t.json_schema else self.select_runtime(agent)
        run_id = await self._runs.start(t.organization_id, agent.id, runtime.name, task_id=t.task_id,
                                        session_id=t.session_id, request_id=t.request_id)
        ctx = CallContext(organization_id=t.organization_id, agent_id=agent.id, task_id=t.task_id, run_id=run_id,
                          request_id=t.request_id, agent_slug=agent.slug)
        req = AgentRunRequest(ctx=ctx, agent=agent, user_message=t.user_message, history=history,
                              max_tokens=t.max_tokens, json_schema=t.json_schema)
        start = time.perf_counter()
        warnings: list[str] = []
        try:
            try:
                result = await runtime.run(req)
            except (BudgetExceeded, ModelCallFailed):
                raise
            except Exception as exc:
                if runtime is self._direct:
                    raise
                # Hermes could not run (unavailable or internal error): degrade to the direct runtime.
                log.warning("hermes_fallback", agent=agent.slug, error=str(exc)[:300])
                warnings.append(f"Hermes unavailable ({type(exc).__name__}); answered without tools")
                await self._audit.write(AuditEvent(actor_type="system", action="runtime.fallback", result="failure",
                                                   detail={"from": runtime.name, "error": str(exc)[:500]}, **base_event))
                result = await self._direct.run(req)
        except Exception as exc:
            dur = int((time.perf_counter() - start) * 1000)
            status = "failed"
            await self._runs.finish(run_id, status, runtime=runtime.name, duration_ms=dur, error=f"{type(exc).__name__}: {exc}")
            await self._audit.write(AuditEvent(actor_type="agent", actor_id=agent.id, action="agent.run",
                                               result="denied" if isinstance(exc, BudgetExceeded) else "failure",
                                               detail={"run_id": str(run_id), "error": str(exc)[:500]}, **base_event))
            raise

        result.warnings = warnings + result.warnings
        await self._runs.finish(run_id, "succeeded" if result.completed else "failed", runtime=result.runtime,
                                duration_ms=result.duration_ms, error=result.error)
        await self._runs.touch_agent(agent.id)
        if t.session_id and t.persist:
            await self._sessions.append(t.organization_id, agent.id, t.session_id, "user", t.user_message, t.task_id)
            if result.text:
                await self._sessions.append(t.organization_id, agent.id, t.session_id, "assistant", result.text,
                                            t.task_id, metadata={"run_id": str(run_id), "model": result.model_id,
                                                                 "runtime": result.runtime})
        await self._audit.write(AuditEvent(
            actor_type="agent", actor_id=agent.id, action="agent.run",
            result="success" if result.completed else "failure",
            detail={"run_id": str(run_id), "runtime": result.runtime, "model": result.model_id,
                    "cost_usd": str(result.cost_usd), "tokens_in": result.usage.input_tokens,
                    "tokens_out": result.usage.output_tokens, "warnings": result.warnings}, **base_event))
        return result


def empty_result(runtime: str) -> AgentRunResult:  # helper for callers/tests
    return AgentRunResult(text="", runtime=runtime, model_id=None, usage=Usage(), cost_usd=Decimal(0),
                          duration_ms=0, completed=False)


__all__ = ["AgentRunner", "TurnInput", "RunLimitExceeded", "replace"]
