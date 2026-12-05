"""Budget enforcement before every model call.

Strategy: reserve the worst-case cost of the call (estimated input + max_tokens output) and refuse if any
scope would exceed its limit. Scopes: task, agent/day, agent/month, organization/day, organization/month.
Days and months follow the organization's timezone (Asia/Jakarta).

Known limitation: concurrent calls are checked independently, so overshoot is bounded by
(concurrent calls x worst-case cost per call). Worker concurrency is configured to keep this small.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID
from zoneinfo import ZoneInfo

from app.repositories.usage import UsageStore


class BudgetExceeded(Exception):
    def __init__(self, scope: str, limit: Decimal, spent: Decimal, needed: Decimal):
        super().__init__(f"{scope} budget exceeded: limit ${limit}, spent ${spent:.4f}, call needs up to ${needed:.4f}")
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
    def __init__(self, store: UsageStore, *, org_daily_usd: Decimal, org_monthly_usd: Decimal, tz: str):
        self._store = store
        self._org_daily = org_daily_usd
        self._org_monthly = org_monthly_usd
        self._tz = tz

    async def check(self, *, organization_id: UUID, reserve_usd: Decimal, agent_id: UUID | None = None,
                    agent_budget: AgentBudget | None = None, task_id: UUID | None = None,
                    now: datetime | None = None) -> None:
        day, month = period_starts(self._tz, now)
        if task_id is not None:
            tb = await self._store.task_budget(task_id)
            if tb is not None:
                spent, limit = tb
                if spent + reserve_usd > limit:
                    raise BudgetExceeded("task", limit, spent, reserve_usd)
        if agent_id is not None and agent_budget is not None:
            for scope, since, limit in (("agent daily", day, agent_budget.daily_usd),
                                        ("agent monthly", month, agent_budget.monthly_usd)):
                spent = await self._store.spend(organization_id, since, agent_id)
                if spent + reserve_usd > limit:
                    raise BudgetExceeded(scope, limit, spent, reserve_usd)
        for scope, since, limit in (("organization daily", day, self._org_daily),
                                    ("organization monthly", month, self._org_monthly)):
            spent = await self._store.spend(organization_id, since)
            if spent + reserve_usd > limit:
                raise BudgetExceeded(scope, limit, spent, reserve_usd)
