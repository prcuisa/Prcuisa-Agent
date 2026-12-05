"""In-memory implementations of repository protocols, for unit tests and offline scenarios only."""
from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

from app.repositories.audit import AuditEvent
from app.repositories.usage import BudgetSnapshot, UsageRecord


class InMemoryUsageStore:
    def __init__(self):
        self.records: list[tuple[datetime, UsageRecord]] = []
        self.tasks: dict[UUID, list[Decimal]] = {}   # task_id -> [spent, limit]
        self.reservations: dict[UUID, tuple] = {}     # id -> (org, agent, task, amount, expires_at)
        self._lock = asyncio.Lock()

    async def record(self, rec: UsageRecord) -> None:
        self.records.append((datetime.now(UTC), rec))
        if rec.ctx.task_id in self.tasks:
            self.tasks[rec.ctx.task_id][0] += rec.cost_usd

    async def spend(self, organization_id, since, agent_id=None) -> Decimal:
        return sum((r.cost_usd for t, r in self.records if t >= since and r.ctx.organization_id == organization_id
                    and (agent_id is None or r.ctx.agent_id == agent_id)), Decimal(0))

    async def task_budget(self, task_id):
        v = self.tasks.get(task_id)
        return None if v is None else (v[0], v[1])

    async def reserve(self, *, organization_id, agent_id, task_id, amount, day_start, month_start, ttl_s, evaluate):
        async with self._lock:
            now = datetime.now(UTC)
            live = [r for r in self.reservations.values() if r[0] == organization_id and r[4] > now]
            org_r = sum((r[3] for r in live), Decimal(0))
            agent_r = sum((r[3] for r in live if r[1] == agent_id), Decimal(0))
            task_r = sum((r[3] for r in live if task_id is not None and r[2] == task_id), Decimal(0))
            tb = self.tasks.get(task_id) if task_id is not None else None
            evaluate(BudgetSnapshot(
                task=None if tb is None else (tb[0] + task_r, tb[1]),
                agent_day=await self.spend(organization_id, day_start, agent_id) + agent_r,
                agent_month=await self.spend(organization_id, month_start, agent_id) + agent_r,
                org_day=await self.spend(organization_id, day_start) + org_r,
                org_month=await self.spend(organization_id, month_start) + org_r))
            rid = uuid.uuid4()
            self.reservations[rid] = (organization_id, agent_id, task_id, amount, now + timedelta(seconds=ttl_s))
            return rid

    async def release(self, reservation_id):
        self.reservations.pop(reservation_id, None)


class InMemoryAuditSink:
    def __init__(self):
        self.events: list[AuditEvent] = []

    async def write(self, event: AuditEvent) -> None:
        self.events.append(event)
