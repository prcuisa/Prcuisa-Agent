"""HermesRuntimeAdapter (ADR-002): runs an agent turn on hermes-agent==0.19.0, embedded in-process.

Everything Hermes-specific lives in this module. Behaviour verified against the installed package:

* ``AIAgent(provider="anthropic", api_mode="anthropic_messages", api_key=..., base_url=..., model=...)``
  selects the native Anthropic Messages client.
* An empty ``api_key`` makes Hermes fall back to ``resolve_anthropic_token()`` (which can find local
  Claude subscription / Claude Code credentials). We refuse to run without an explicit production key.
* ``enabled_toolsets=None`` exposes ALL tools (28 in this build); ``[]`` exposes none. We always pass a list.
* In a non-interactive context Hermes AUTO-APPROVES dangerous terminal commands, unless
  ``HERMES_CRON_SESSION`` is set and ``approvals.cron_mode`` is ``deny``. We set both (fail closed).
* Hermes makes "auxiliary" LLM calls (compression, vision, titles, ...) through an auto-detected provider
  chain that includes OpenRouter/Nous. Our per-agent config disables those features and pins every
  auxiliary task to Anthropic, so content can only go to the provider we chose.
* ``set_hermes_home_override()`` is a ContextVar, so it is set inside the worker thread.
* Token counters (``session_input_tokens`` etc.) are read after the run; cost is computed with OUR price
  book and written to model_usage — Hermes' own estimate is not trusted for billing.
"""
from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml

from app.core.logging import get_logger, quiet_content_loggers
from app.models.budget import BudgetGuard
from app.models.pricing import PriceBook
from app.models.types import Tier, Usage
from app.repositories.usage import UsageRecord, UsageStore
from app.runtime.base import AgentRunRequest, AgentRunResult, RuntimeUnavailable

log = get_logger("hermes_runtime")

WORKSPACE_TOOLSETS = frozenset({"file", "terminal", "code_execution"})
AUXILIARY_TASKS = (
    "approval", "background_review", "compression", "curator", "goal_judge", "kanban_decomposer", "mcp",
    "memory_query_rewrite", "moa_aggregator", "moa_reference", "monitor", "profile_describer", "skills_hub",
    "title_generation", "triage_specifier", "tts_audio_tags", "vision", "web_extract",
)
# Constructor arguments we depend on (checked by the contract test against the installed version).
REQUIRED_AIAGENT_ARGS = (
    "base_url", "api_key", "provider", "api_mode", "model", "max_iterations", "enabled_toolsets",
    "quiet_mode", "session_id", "platform", "user_id", "skip_context_files", "load_soul_identity",
    "skip_memory", "max_tokens", "save_trajectories",
)


def hermes_config(lightweight_model: str) -> dict[str, Any]:
    """Locked-down per-agent Hermes config. Contains no secrets."""
    return {
        # Explicit context window: stops Hermes probing the endpoint (/v1/models, /api/tags, /props, ...)
        # with our key to discover it. All current Claude tiers have a 1M-token window.
        "model": {"context_length": 1_000_000},
        "logging": {"level": "WARNING"},
        "compression": {"enabled": False},
        "curator": {"enabled": False},
        "memory": {"memory_enabled": False, "user_profile_enabled": False},
        "approvals": {"mode": "manual", "cron_mode": "deny"},
        "checkpoints": {"enabled": False},
        "fallback_providers": [],
        "security": {"allow_lazy_installs": False, "tirith_fail_open": False,
                     "allow_private_urls": False, "redact_secrets": True},
        "auxiliary": {t: {"provider": "anthropic", "model": lightweight_model} for t in AUXILIARY_TASKS},
    }


def _default_factory() -> tuple[Callable[..., Any], Callable[[Any], Any], Callable[[Any], None]]:
    try:
        from hermes_constants import reset_hermes_home_override, set_hermes_home_override
        from run_agent import AIAgent
    except ImportError as exc:  # pragma: no cover - exercised when the hermes extra is not installed
        raise RuntimeUnavailable(f"hermes-agent not importable: {exc}") from exc
    return AIAgent, set_hermes_home_override, reset_hermes_home_override



class _StillRunning(Exception):
    """Internal: a timed-out Hermes run whose thread is still going; carries the result to return."""
    def __init__(self, result):
        super().__init__("hermes run still running")
        self.result = result

class HermesRuntimeAdapter:
    name = "hermes"

    def __init__(self, *, api_key: str | None, base_url: str, home_root: Path, tier_models: dict[Tier, str],
                 prices: PriceBook, resolve=None, usage: UsageStore, budget: BudgetGuard, max_iterations: int = 12,
                 run_timeout_s: float = 600.0, run_reserve_usd: Decimal = Decimal("0.50"),
                 allow_workspace_tools: bool = False, factory=None):
        self._api_key = api_key
        self._base_url = base_url
        self._home_root = home_root
        self._tier_models = tier_models            # Anthropic model ids only (bare, no provider prefix)
        self._resolve = resolve or (lambda spec: ("anthropic", spec))
        self._prices = prices
        self._usage = usage
        self._budget = budget
        self._max_iterations = max_iterations
        self._timeout = run_timeout_s
        self._reserve = run_reserve_usd
        self._allow_workspace = allow_workspace_tools
        self._factory = factory
        # Process-wide: every Hermes run in this service is non-interactive, so make dangerous-command
        # approval fail CLOSED (see module docstring).
        os.environ["HERMES_CRON_SESSION"] = "1"
        # Hermes logs turn previews (user message snippets) at INFO into a process-wide agent.log and into
        # our stdout; the Anthropic SDK logs full request bodies at DEBUG. Keep both at WARNING.
        quiet_content_loggers()
        self._root_prepared = False

    # ------------------------------------------------------------------ helpers
    def model_for(self, agent) -> str | None:
        """The Anthropic model id this agent would run on, or None when its model is on another provider."""
        if agent.model_id_override:
            name, model = self._resolve(agent.model_id_override)
            return model if name == "anthropic" else None
        return self._tier_models.get(agent.tier)

    def can_serve(self, agent) -> bool:
        return self.model_for(agent) is not None

    def effective_toolsets(self, toolsets: tuple[str, ...]) -> list[str]:
        """Always a list (never None). Workspace toolsets only when explicitly enabled."""
        return [t for t in toolsets if self._allow_workspace or t not in WORKSPACE_TOOLSETS]

    def _write_config(self, home: Path) -> None:
        cfg = home / "config.yaml"
        aux = self._tier_models.get("lightweight") or next(iter(self._tier_models.values()))
        content = yaml.safe_dump(hermes_config(aux), sort_keys=True)
        if not cfg.exists() or cfg.read_text() != content:
            cfg.write_text(content)

    def prepare_home(self, slug: str) -> Path:
        if not self._root_prepared:
            # Process-level Hermes state (logging, state.db) uses the root HERMES_HOME, not the override.
            self._home_root.mkdir(parents=True, exist_ok=True, mode=0o700)
            self._write_config(self._home_root)
            self._root_prepared = True
        home = self._home_root / slug
        home.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._write_config(home)
        return home

    # ------------------------------------------------------------------ run
    async def run(self, req: AgentRunRequest) -> AgentRunResult:
        if not self._api_key:
            raise RuntimeUnavailable("ANTHROPIC_API_KEY not set; refusing Hermes credential auto-discovery")
        agent_cls, set_home, reset_home = (self._factory or _default_factory)()
        a = req.agent
        model_id = self.model_for(a)
        if model_id is None:
            raise RuntimeUnavailable("this agent's model is not an Anthropic model; Hermes cannot run it")
        self._prices.get(model_id)
        reservation = await self._budget.reserve(organization_id=req.ctx.organization_id, reserve_usd=self._reserve,
                                                 agent_id=req.ctx.agent_id, agent_budget=a.budget,
                                                 task_id=req.ctx.task_id)
        hold = False
        try:
            return await self._run_reserved(req, a, model_id, agent_cls, set_home, reset_home)
        except _StillRunning as exc:
            # The thread cannot be killed and may keep spending: keep the reservation until it expires.
            hold = True
            return exc.result
        finally:
            if not hold:
                await self._budget.release(reservation)

    async def _run_reserved(self, req, a, model_id, agent_cls, set_home, reset_home) -> AgentRunResult:
        home = self.prepare_home(a.slug)
        toolsets = self.effective_toolsets(a.hermes_toolsets)
        session_id = str(req.ctx.run_id or req.ctx.task_id or req.ctx.request_id or a.slug)
        history = [{"role": m.role, "content": m.content} for m in req.history]

        def _run_sync() -> tuple[dict, Usage]:
            token = set_home(str(home))
            try:
                agent = agent_cls(
                    provider="anthropic", api_mode="anthropic_messages", api_key=self._api_key,
                    base_url=self._base_url, model=model_id, max_iterations=self._max_iterations,
                    enabled_toolsets=toolsets, quiet_mode=True, session_id=session_id, platform="prcuisa",
                    user_id=str(req.ctx.organization_id), skip_context_files=True, load_soul_identity=False,
                    skip_memory=True, max_tokens=req.max_tokens, save_trajectories=False,
                )
                result = agent.run_conversation(
                    user_message=req.user_message, system_message=a.system_prompt,
                    conversation_history=history, task_id=session_id)
                usage = Usage(
                    input_tokens=int(getattr(agent, "session_input_tokens", 0) or 0),
                    output_tokens=int(getattr(agent, "session_output_tokens", 0) or 0),
                    cache_read_tokens=int(getattr(agent, "session_cache_read_tokens", 0) or 0),
                    cache_write_tokens=int(getattr(agent, "session_cache_write_tokens", 0) or 0))
                return result, usage
            finally:
                reset_home(token)
                self._prune_dumps(home)

        start = time.perf_counter()
        try:
            result, usage = await asyncio.wait_for(asyncio.to_thread(_run_sync), timeout=self._timeout)
        except TimeoutError:
            # The worker thread cannot be killed; it finishes in the background bounded by max_iterations.
            dur = int((time.perf_counter() - start) * 1000)
            await self._record(req, model_id, a.tier, Usage(), Decimal(0), dur, False, "timeout")
            raise _StillRunning(AgentRunResult(text="", runtime=self.name, model_id=model_id, usage=Usage(),
                                               cost_usd=Decimal(0), duration_ms=dur, completed=False,
                                               error=f"Hermes run exceeded {self._timeout:.0f}s")) from None
        dur = int((time.perf_counter() - start) * 1000)
        failed = bool(result.get("failed")) or not result.get("completed", False)
        error = result.get("error")
        cost = self._prices.cost(model_id, usage)
        await self._record(req, model_id, a.tier, usage, cost, dur, not failed, error)
        refused = bool(error and "content_policy" in str(error))
        return AgentRunResult(text=result.get("final_response") or "", runtime=self.name, model_id=model_id,
                              usage=usage, cost_usd=cost, duration_ms=dur, completed=not failed,
                              error=str(error)[:2000] if error else None, refused=refused)

    @staticmethod
    def _prune_dumps(home: Path) -> None:
        """Hermes writes full request bodies (prompts + conversation, not the key) to sessions/request_dump_*.json
        on API errors. The error is already in our logs and model_usage; delete the copies on disk."""
        for f in (home / "sessions").glob("request_dump_*.json"):
            try:
                f.unlink()
                log.info("hermes_dump_deleted", file=f.name)
            except OSError:
                pass

    async def _record(self, req, model_id, tier, usage, cost, dur, success, error) -> None:
        try:
            await self._usage.record(UsageRecord(ctx=req.ctx, provider="anthropic", model_id=model_id, tier=tier,
                                                 usage=usage, cost_usd=cost, duration_ms=dur, success=success,
                                                 error=f"hermes: {error}" if error else None))
        except Exception as exc:
            log.error("usage_record_failed", error=str(exc), model=model_id, cost=str(cost))
