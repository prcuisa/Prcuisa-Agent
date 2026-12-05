"""Agent registry: combines static definitions (YAML: role, tools, toolsets) with live DB state
(status, model override, prompt override, budgets edited from the dashboard)."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import asyncpg

from app.agents.definitions import AgentDefinition, compose_system_prompt
from app.models.budget import AgentBudget
from app.models.types import Tier


class AgentNotFound(LookupError):
    pass


class AgentUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class AgentProfile:
    id: UUID
    organization_id: UUID
    slug: str
    name: str
    status: str
    tier: Tier
    model_id_override: str | None
    system_prompt: str
    hermes_toolsets: tuple[str, ...]
    budget: AgentBudget
    daily_run_limit: int
    definition: AgentDefinition

    def ensure_runnable(self) -> None:
        if self.status in ("paused", "disabled"):
            raise AgentUnavailable(f"agent {self.slug} is {self.status}")


class AgentRegistry:
    def __init__(self, pool: asyncpg.Pool, definitions: dict[str, AgentDefinition], agents_dir: Path):
        self._pool = pool
        self._defs = definitions
        self._dir = agents_dir

    def definition(self, slug: str) -> AgentDefinition:
        try:
            return self._defs[slug]
        except KeyError:
            raise AgentNotFound(slug) from None

    async def get(self, organization_id: UUID, slug: str) -> AgentProfile:
        d = self.definition(slug)
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                """SELECT id, organization_id, slug, name, status::text, model_tier::text, model_id_override,
                          system_prompt_override, daily_budget_usd, monthly_budget_usd, daily_run_limit
                   FROM public.agents WHERE organization_id = $1 AND slug = $2""", organization_id, slug)
        if row is None:
            raise AgentNotFound(slug)
        return AgentProfile(
            id=row["id"], organization_id=row["organization_id"], slug=slug, name=row["name"],
            status=row["status"], tier=row["model_tier"], model_id_override=row["model_id_override"],
            system_prompt=compose_system_prompt(self._dir, slug, row["system_prompt_override"]),
            hermes_toolsets=d.hermes_toolsets,
            budget=AgentBudget(Decimal(row["daily_budget_usd"]), Decimal(row["monthly_budget_usd"])),
            daily_run_limit=row["daily_run_limit"], definition=d)

    async def list(self, organization_id: UUID) -> list[AgentProfile]:
        return [await self.get(organization_id, s) for s in sorted(self._defs, key=lambda x: self._defs[x].code)]
