"""In-memory implementations of repository protocols, for unit tests and offline scenarios only."""
from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from app.repositories.audit import AuditEvent
from app.repositories.usage import UsageRecord


class InMemoryUsageStore:
    def __init__(self):
        self.records: list[tuple[datetime, UsageRecord]] = []
        self.tasks: dict[UUID, list[Decimal]] = {}   # task_id -> [spent, limit]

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


class InMemoryAuditSink:
    def __init__(self):
        self.events: list[AuditEvent] = []

    async def write(self, event: AuditEvent) -> None:
        self.events.append(event)
