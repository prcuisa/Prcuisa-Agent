"""Append-only audit trail (the table rejects UPDATE/DELETE)."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Literal, Protocol
from uuid import UUID

import asyncpg

from app.core.logging import get_logger, request_id_var

log = get_logger("audit")


@dataclass(frozen=True)
class AuditEvent:
    organization_id: UUID
    actor_type: Literal["user", "agent", "system"]
    action: str
    result: Literal["success", "failure", "denied"]
    actor_id: UUID | None = None
    target_type: str | None = None
    target_id: str | None = None
    agent_id: UUID | None = None
    task_id: UUID | None = None
    detail: dict = field(default_factory=dict)


class AuditSink(Protocol):
    async def write(self, event: AuditEvent) -> None: ...


class PgAuditSink:
    def __init__(self, pool: asyncpg.Pool):
        self._pool = pool

    async def write(self, e: AuditEvent) -> None:
        async with self._pool.acquire() as conn:
            await conn.execute(
                """INSERT INTO public.audit_logs (organization_id, actor_type, actor_id, action, target_type,
                     target_id, agent_id, task_id, request_id, result, detail)
                   VALUES ($1,$2::public.actor_type,$3,$4,$5,$6,$7,$8,$9,$10,$11::jsonb)""",
                e.organization_id, e.actor_type, e.actor_id, e.action, e.target_type, e.target_id,
                e.agent_id, e.task_id, request_id_var.get(), e.result, json.dumps(e.detail, default=str))
        log.info("audit", action=e.action, result=e.result, agent_id=str(e.agent_id) if e.agent_id else None)
