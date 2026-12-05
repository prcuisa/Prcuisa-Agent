"""model_usage persistence + spend queries used by budget enforcement."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Protocol
from uuid import UUID

import asyncpg

from app.models.types import CallContext, Tier, Usage


@dataclass(frozen=True)
class UsageRecord:
    ctx: CallContext
    provider: str
    model_id: str
    tier: Tier | None
    usage: Usage
    cost_usd: Decimal
    duration_ms: int
    success: bool
    error: str | None = None


class UsageStore(Protocol):
    async def record(self, rec: UsageRecord) -> None: ...
    async def spend(self, organization_id: UUID, since: datetime, agent_id: UUID | None = None) -> Decimal: ...
    async def task_budget(self, task_id: UUID) -> tuple[Decimal, Decimal] | None: ...


class PgUsageStore:
    def __init__(self, pool: asyncpg.Pool):
        self._pool = pool

    async def record(self, rec: UsageRecord) -> None:
        c = rec.ctx
        async with self._pool.acquire() as conn, conn.transaction():
            await conn.execute(
                """INSERT INTO public.model_usage
                     (organization_id, agent_id, task_id, run_id, provider, model_id, tier, input_tokens,
                      output_tokens, cache_read_tokens, cache_write_tokens, estimated_cost_usd, duration_ms,
                      success, error, request_id)
                   VALUES ($1,$2,$3,$4,$5,$6,$7::public.model_tier,$8,$9,$10,$11,$12,$13,$14,$15,$16)""",
                c.organization_id, c.agent_id, c.task_id, c.run_id, rec.provider, rec.model_id, rec.tier,
                rec.usage.input_tokens, rec.usage.output_tokens, rec.usage.cache_read_tokens,
                rec.usage.cache_write_tokens, rec.cost_usd, rec.duration_ms, rec.success,
                (rec.error or None) and rec.error[:2000], c.request_id)
            if c.task_id is not None and rec.cost_usd > 0:
                await conn.execute(
                    "UPDATE public.tasks SET cost_spent_usd = cost_spent_usd + $1 WHERE id = $2 AND organization_id = $3",
                    rec.cost_usd, c.task_id, c.organization_id)

    async def spend(self, organization_id: UUID, since: datetime, agent_id: UUID | None = None) -> Decimal:
        async with self._pool.acquire() as conn:
            if agent_id is None:
                v = await conn.fetchval(
                    "SELECT coalesce(sum(estimated_cost_usd),0) FROM public.model_usage "
                    "WHERE organization_id = $1 AND created_at >= $2", organization_id, since)
            else:
                v = await conn.fetchval(
                    "SELECT coalesce(sum(estimated_cost_usd),0) FROM public.model_usage "
                    "WHERE organization_id = $1 AND agent_id = $2 AND created_at >= $3",
                    organization_id, agent_id, since)
        return Decimal(v)

    async def task_budget(self, task_id: UUID) -> tuple[Decimal, Decimal] | None:
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow("SELECT cost_spent_usd, cost_limit_usd FROM public.tasks WHERE id = $1", task_id)
        return None if row is None else (Decimal(row["cost_spent_usd"]), Decimal(row["cost_limit_usd"]))
