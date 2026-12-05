"""Builds the runtime object graph from settings (composition root)."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

import asyncpg

from app.agents.definitions import AgentDefinition
from app.agents.registry import AgentRegistry
from app.config import Settings
from app.models.budget import BudgetGuard
from app.models.pricing import PriceBook
from app.models.providers.anthropic import AnthropicProvider
from app.models.providers.base import ModelProvider
from app.models.router import ModelRouter, RouterConfig
from app.repositories.audit import PgAuditSink
from app.repositories.runs import RunRepository
from app.repositories.sessions import SessionRepository
from app.repositories.usage import PgUsageStore
from app.runtime.direct import DirectClaudeRuntime
from app.runtime.hermes import HermesRuntimeAdapter
from app.runtime.runner import AgentRunner


@dataclass
class Services:
    router: ModelRouter
    runner: AgentRunner
    registry: AgentRegistry
    sessions: SessionRepository
    hermes: HermesRuntimeAdapter | None


def tier_models(s: Settings) -> dict:
    return {"strong": s.strong_model_id, "default": s.default_model_id, "lightweight": s.lightweight_model_id}


def build_services(settings: Settings, pool: asyncpg.Pool, definitions: dict[str, AgentDefinition],
                   provider: ModelProvider | None = None, runtime_mode: str = "auto") -> Services:
    prices = PriceBook.from_settings(settings.model_pricing_json)
    usage, audit = PgUsageStore(pool), PgAuditSink(pool)
    budget = BudgetGuard(usage, org_daily_usd=Decimal(str(settings.org_daily_budget_usd)),
                         org_monthly_usd=Decimal(str(settings.org_monthly_budget_usd)), tz=settings.timezone)
    api_key = settings.anthropic_api_key.get_secret_value() if settings.anthropic_api_key else None
    if provider is None:
        if not api_key:
            raise RuntimeError("ANTHROPIC_API_KEY is not configured; model calls are unavailable")
        provider = AnthropicProvider(api_key=api_key, base_url=settings.anthropic_base_url,
                                     timeout_s=settings.model_timeout_s, server_fallbacks=settings.model_server_fallbacks)
    tiers = tier_models(settings)
    router = ModelRouter(
        provider=provider, prices=prices, usage=usage, budget=budget, audit=audit,
        config=RouterConfig(tier_models=tiers, max_attempts_per_model=settings.model_max_attempts,
                            lightweight_max_input_tokens=settings.lightweight_max_input_tokens,
                            tier_effort={"strong": settings.model_effort_strong, "default": settings.model_effort_default,
                                         "lightweight": settings.model_effort_lightweight}))
    hermes = None
    if settings.hermes_enabled:
        hermes = HermesRuntimeAdapter(
            api_key=api_key, base_url=settings.anthropic_base_url, home_root=settings.hermes_home_root,
            tier_models=tiers, prices=prices, usage=usage, budget=budget,
            max_iterations=settings.hermes_max_iterations, run_timeout_s=settings.hermes_run_timeout_s,
            run_reserve_usd=Decimal(str(settings.hermes_run_reserve_usd)),
            allow_workspace_tools=settings.hermes_allow_workspace_tools)
    registry = AgentRegistry(pool, definitions, settings.agents_dir)
    sessions = SessionRepository(pool)
    runner = AgentRunner(registry=registry, sessions=sessions, runs=RunRepository(pool), audit=audit,
                         direct=DirectClaudeRuntime(router), hermes=hermes, tz=settings.timezone, mode=runtime_mode)
    return Services(router=router, runner=runner, registry=registry, sessions=sessions, hermes=hermes)
