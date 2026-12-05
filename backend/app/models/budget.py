"""Budget enforcement before every model call.

Strategy: reserve the worst-case cost of the call (estimated input + max_tokens output) and refuse if any
scope would exceed its limit. Scopes: task, agent/day, agent/month, organization/day, organization/month.
Days and months follow the organization's timezone (Asia/Jakarta).

Reservations are atomic (Phase 6): the store checks recorded spend PLUS live reservations and writes the new
reservation under one per-organization lock, so concurrent calls cannot jointly overshoot a limit. The
reservation is released once the call has been accounted (usage recorded first, then release, so spend is
never under-counted). A crashed worker's reservation expires after `ttl_s`.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID
from zoneinfo import ZoneInfo

from app.repositories.usage import BudgetSnapshot, UsageStore


class BudgetExceeded(Exception):
    def __init__(self, scope: str, limit: Decimal, spent: Decimal, needed: Decimal):
        super().__init__(f"{scope} budget exceeded: limit ${limit}, committed ${spent:.4f}, call needs up to ${needed:.4f}")
        self.scope, self.limit, self.spent, self.needed = scope, limit, spent, needed


@dataclass(frozen=True)
class AgentBudget:
    daily_usd: Decimal
    monthly_usd: Decimal


def period_starts(tz: str, now: datetime | None = None) -> tuple[datetime, datetime]:
    local = (now or datetime.now(UTC)).astimezone(ZoneInfo(tz))
    day = local.replace(hour=0, minute=0, second=0, microsecond=0)
    month = day.replace(day=1)
    return day.astimezone(UTC), month.astimezone(UTC)


class BudgetGuard:
    def __init__(self, store: UsageStore, *, org_daily_usd: Decimal, org_monthly_usd: Decimal, tz: str,
                 reservation_ttl_s: int = 1200):
        self._store = store
        self._org_daily = org_daily_usd
        self._org_monthly = org_monthly_usd
        self._tz = tz
        self._ttl = reservation_ttl_s

    async def reserve(self, *, organization_id: UUID, reserve_usd: Decimal, agent_id: UUID | None = None,
                      agent_budget: AgentBudget | None = None, task_id: UUID | None = None,
                      now: datetime | None = None) -> UUID:
        """Atomically check every scope and hold `reserve_usd`. Raises BudgetExceeded. Release with release()."""
        day, month = period_starts(self._tz, now)

        def evaluate(s: BudgetSnapshot) -> None:
            if s.task is not None:
                committed, limit = s.task
                if committed + reserve_usd > limit:
                    raise BudgetExceeded("task", limit, committed, reserve_usd)
            if agent_budget is not None and agent_id is not None:
                for scope, committed, limit in (("agent daily", s.agent_day, agent_budget.daily_usd),
                                                ("agent monthly", s.agent_month, agent_budget.monthly_usd)):
                    if committed + reserve_usd > limit:
                        raise BudgetExceeded(scope, limit, committed, reserve_usd)
            for scope, committed, limit in (("organization daily", s.org_day, self._org_daily),
                                            ("organization monthly", s.org_month, self._org_monthly)):
                if committed + reserve_usd > limit:
                    raise BudgetExceeded(scope, limit, committed, reserve_usd)

        return await self._store.reserve(organization_id=organization_id, agent_id=agent_id, task_id=task_id,
                                         amount=reserve_usd, day_start=day, month_start=month, ttl_s=self._ttl,
                                         evaluate=evaluate)

    async def release(self, reservation_id: UUID | None) -> None:
        if reservation_id is not None:
            await self._store.release(reservation_id)

    async def check(self, **kwargs) -> None:
        """Check without holding (reserve + immediate release). Prefer reserve() around a real call."""
        await self.release(await self.reserve(**kwargs))
