"""Approval engine (ADR-008): requests bound to a payload hash, single use, expiring.

An agent may request approval only for an action it is granted with ``requires_approval: true`` in its YAML
(e.g. Echo -> content.publish), or a CEO decision (``decision.request``) if it holds ``approvals.request``.
Approving does NOT perform anything by itself: an executor must call ``consume()`` with the exact same payload,
which verifies the hash, the status and the expiry and marks the approval used, atomically. No executors exist
yet (the integrations are not built), so approved actions are recorded as approved-but-not-executed."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from uuid import UUID

import asyncpg

from app.agents.definitions import AgentDefinition
from app.orchestration.memory import has_grant

DECISION_ACTION = "decision.request"


class ApprovalDenied(PermissionError):
    pass


class ApprovalNotUsable(Exception):
    pass


def action_hash(organization_id: UUID, agent_id: UUID, task_id: UUID | None, action_type: str, payload: dict) -> str:
    canonical = json.dumps({"org": str(organization_id), "agent": str(agent_id), "task": str(task_id) if task_id else None,
                            "action": action_type, "payload": payload}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def may_request(d: AgentDefinition, action_type: str) -> bool:
    if action_type == DECISION_ACTION:
        return has_grant(d, "approvals.request", "write")
    return any(g.tool == action_type and g.requires_approval for g in d.tools)


@dataclass(frozen=True)
class Approval:
    id: UUID
    task_id: UUID | None
    agent_slug: str
    action_type: str
    summary: str
    risk_level: str
    status: str
    estimated_cost_usd: Decimal | None
    expires_at: datetime

    @property
    def short_id(self) -> str:
        return str(self.id)[:8]


_SELECT = """SELECT ap.id, ap.task_id, a.slug AS agent_slug, ap.action_type, ap.summary, ap.risk_level::text AS risk_level,
  ap.status::text AS status, ap.estimated_cost_usd, ap.expires_at
  FROM public.approvals ap JOIN public.agents a ON a.id = ap.requested_by_agent_id"""


class ApprovalService:
    def __init__(self, pool: asyncpg.Pool, ttl_hours: float = 72):
        self._pool, self._ttl = pool, ttl_hours

    async def request(self, *, organization_id: UUID, agent: AgentDefinition, agent_id: UUID, task_id: UUID | None,
                      action_type: str, summary: str, payload: dict, risk_level: str,
                      estimated_cost_usd: float | None = None) -> Approval:
        if not may_request(agent, action_type):
            raise ApprovalDenied(f"{agent.slug} is not granted '{action_type}' with approval")
        h = action_hash(organization_id, agent_id, task_id, action_type, payload)
        row = await self._pool.fetchrow(
            """INSERT INTO public.approvals (organization_id, task_id, requested_by_agent_id, action_type, action_payload,
                 action_hash, summary, risk_level, estimated_cost_usd, expires_at)
               VALUES ($1,$2,$3,$4,$5::jsonb,$6,$7,$8::public.risk_level,$9, now() + make_interval(hours => $10::int))
               RETURNING id""",
            organization_id, task_id, agent_id, action_type, json.dumps(payload), h, summary[:1000], risk_level,
            estimated_cost_usd, int(self._ttl))
        return await self.get(row["id"])

    async def get(self, approval_id: UUID) -> Approval | None:
        row = await self._pool.fetchrow(f"{_SELECT} WHERE ap.id = $1", approval_id)
        return Approval(**dict(row)) if row else None

    async def pending(self, organization_id: UUID, limit: int = 10) -> list[Approval]:
        rows = await self._pool.fetch(
            f"{_SELECT} WHERE ap.organization_id = $1 AND ap.status = 'PENDING' AND ap.expires_at > now() "
            "ORDER BY ap.created_at LIMIT $2", organization_id, limit)
        return [Approval(**dict(r)) for r in rows]

    async def resolve_prefix(self, organization_id: UUID, prefix: str) -> list[UUID]:
        if not (4 <= len(prefix) <= 36) or any(c not in "0123456789abcdef-" for c in prefix.lower()):
            return []
        rows = await self._pool.fetch(
            "SELECT id FROM public.approvals WHERE organization_id = $1 AND id::text LIKE $2 || '%' LIMIT 2",
            organization_id, prefix.lower())
        return [r["id"] for r in rows]

    async def decide(self, *, approval_id: UUID, approve: bool, telegram_user_id: int | None = None,
                     user_id: UUID | None = None, note: str | None = None) -> Approval | None:
        """PENDING -> APPROVED/REJECTED, once, only before expiry. None if not pending (or expired)."""
        executed = None if not approve else json.dumps(
            {"executed": False, "reason": "no executor is configured for this action yet"})
        row = await self._pool.fetchrow(
            """UPDATE public.approvals SET status = $2::public.approval_status, decided_at = now(),
                 decided_by_user_id = $3, decided_by_telegram_user_id = $4, decision_note = $5,
                 execution_result = $6::jsonb
               WHERE id = $1 AND status = 'PENDING' AND expires_at > now() RETURNING id""",
            approval_id, "APPROVED" if approve else "REJECTED", user_id, telegram_user_id,
            (note or "")[:2000] or None, executed)
        return await self.get(row["id"]) if row else None

    async def consume(self, *, approval_id: UUID, organization_id: UUID, agent_id: UUID, task_id: UUID | None,
                      action_type: str, payload: dict) -> None:
        """For executors: the action may run only if this succeeds."""
        h = action_hash(organization_id, agent_id, task_id, action_type, payload)
        ok = await self._pool.fetchval(
            """UPDATE public.approvals SET consumed_at = now()
               WHERE id = $1 AND organization_id = $2 AND status = 'APPROVED' AND consumed_at IS NULL
                 AND expires_at > now() AND action_hash = $3 AND action_type = $4
               RETURNING true""", approval_id, organization_id, h, action_type)
        if not ok:
            raise ApprovalNotUsable("approval is not approved, expired, already used, or the action differs")

    async def expire_due(self) -> int:
        res = await self._pool.execute(
            "UPDATE public.approvals SET status = 'EXPIRED' WHERE status = 'PENDING' AND expires_at <= now()")
        return int(res.split()[-1])
