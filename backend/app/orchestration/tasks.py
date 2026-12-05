"""Task persistence. Postgres is the source of truth; every status change is a guarded UPDATE (expected status
and, for running tasks, the claimed version) plus a task_events row in the same transaction."""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import asyncpg

TERMINAL = frozenset({"COMPLETED", "FAILED", "CANCELLED"})
SETTLED = TERMINAL | {"BLOCKED"}          # a subtask in one of these no longer holds its parent

_COLUMNS = """t.id, t.organization_id, t.parent_task_id, t.root_task_id, t.assigned_agent_id, a.slug AS agent_slug,
  t.created_by_type::text AS created_by_type, t.title, t.description, t.priority::text AS priority,
  t.status::text AS status, t.stage, t.input_payload, t.output_payload, t.error, t.delegation_depth,
  t.retry_count, t.max_retries, t.execution_count, t.max_executions, t.max_runtime_seconds, t.cost_limit_usd,
  t.cost_spent_usd, t.depends_on, t.version, t.origin, t.not_before, t.created_at, t.completed_at"""


def _json(v: Any) -> Any:
    return json.loads(v) if isinstance(v, str) else v


@dataclass(frozen=True)
class Task:
    id: UUID
    organization_id: UUID
    parent_task_id: UUID | None
    root_task_id: UUID | None
    assigned_agent_id: UUID | None
    agent_slug: str | None
    created_by_type: str
    title: str
    description: str
    priority: str
    status: str
    stage: str
    input_payload: dict
    output_payload: dict | None
    error: str | None
    delegation_depth: int
    retry_count: int
    max_retries: int
    execution_count: int
    max_executions: int
    max_runtime_seconds: int
    cost_limit_usd: Decimal
    cost_spent_usd: Decimal
    depends_on: tuple[UUID, ...]
    version: int
    origin: dict
    not_before: datetime | None
    created_at: datetime
    completed_at: datetime | None

    @property
    def root_id(self) -> UUID:
        return self.root_task_id or self.id

    @property
    def short_id(self) -> str:
        return str(self.id)[:8]

    @classmethod
    def from_row(cls, r: asyncpg.Record) -> "Task":
        d = dict(r)
        d["input_payload"] = _json(d["input_payload"]) or {}
        d["output_payload"] = _json(d["output_payload"])
        d["origin"] = _json(d["origin"]) or {}
        d["depends_on"] = tuple(d["depends_on"] or ())
        return cls(**d)


@dataclass(frozen=True)
class NewTask:
    organization_id: UUID
    agent_id: UUID
    title: str
    description: str
    stage: str = "execute"
    created_by_type: str = "user"
    created_by_agent_id: UUID | None = None
    parent_task_id: UUID | None = None
    root_task_id: UUID | None = None
    delegation_depth: int = 0
    priority: str = "normal"
    input_payload: dict | None = None
    origin: dict | None = None
    depends_on: tuple[UUID, ...] = ()
    cost_limit_usd: Decimal = Decimal("1")
    max_retries: int = 2
    max_runtime_seconds: int = 900
    dedupe_key: str | None = None


class TaskRepository:
    def __init__(self, pool: asyncpg.Pool):
        self.pool = pool

    # ---------------------------------------------------------------- reads
    async def get(self, task_id: UUID, conn=None) -> Task | None:
        q = f"SELECT {_COLUMNS} FROM public.tasks t LEFT JOIN public.agents a ON a.id = t.assigned_agent_id WHERE t.id = $1"
        row = await (conn or self.pool).fetchrow(q, task_id)
        return Task.from_row(row) if row else None

    async def children(self, parent_id: UUID) -> list[Task]:
        rows = await self.pool.fetch(
            f"""SELECT {_COLUMNS} FROM public.tasks t LEFT JOIN public.agents a ON a.id = t.assigned_agent_id
                WHERE t.parent_task_id = $1 ORDER BY t.created_at, t.id""", parent_id)
        return [Task.from_row(r) for r in rows]

    async def by_ids(self, ids: tuple[UUID, ...]) -> list[Task]:
        if not ids:
            return []
        rows = await self.pool.fetch(
            f"""SELECT {_COLUMNS} FROM public.tasks t LEFT JOIN public.agents a ON a.id = t.assigned_agent_id
                WHERE t.id = ANY($1::uuid[]) ORDER BY t.created_at""", list(ids))
        return [Task.from_row(r) for r in rows]

    async def recent_roots(self, organization_id: UUID, limit: int = 10) -> list[Task]:
        rows = await self.pool.fetch(
            f"""SELECT {_COLUMNS} FROM public.tasks t LEFT JOIN public.agents a ON a.id = t.assigned_agent_id
                WHERE t.organization_id = $1 AND t.parent_task_id IS NULL ORDER BY t.created_at DESC LIMIT $2""",
            organization_id, limit)
        return [Task.from_row(r) for r in rows]

    async def resolve_prefix(self, organization_id: UUID, prefix: str) -> list[UUID]:
        if not (4 <= len(prefix) <= 36) or any(c not in "0123456789abcdef-" for c in prefix.lower()):
            return []
        rows = await self.pool.fetch(
            "SELECT id FROM public.tasks WHERE organization_id = $1 AND id::text LIKE $2 || '%' LIMIT 2",
            organization_id, prefix.lower())
        return [r["id"] for r in rows]

    async def tree_stats(self, root_id: UUID) -> tuple[int, Decimal]:
        row = await self.pool.fetchrow(
            "SELECT count(*) AS n, COALESCE(sum(cost_spent_usd), 0) AS spent FROM public.tasks WHERE id = $1 OR root_task_id = $1",
            root_id)
        return row["n"], row["spent"]

    async def tree_ids(self, root_id: UUID) -> list[UUID]:
        rows = await self.pool.fetch("SELECT id FROM public.tasks WHERE id = $1 OR root_task_id = $1", root_id)
        return [r["id"] for r in rows]

    # ---------------------------------------------------------------- writes
    async def create(self, t: NewTask, conn=None) -> tuple[UUID, bool]:
        """Returns (task_id, created). With a dedupe_key, a second create returns the existing task."""
        async def _do(c):
            row = await c.fetchrow(
                """INSERT INTO public.tasks (organization_id, parent_task_id, root_task_id, assigned_agent_id,
                     created_by_type, created_by_agent_id, title, description, priority, stage, input_payload,
                     origin, depends_on, delegation_depth, cost_limit_usd, max_retries, max_runtime_seconds, dedupe_key)
                   VALUES ($1,$2,$3,$4,$5::public.actor_type,$6,$7,$8,$9::public.task_priority,$10,$11::jsonb,
                     $12::jsonb,$13::uuid[],$14,$15,$16,$17,$18)
                   ON CONFLICT (organization_id, dedupe_key) WHERE dedupe_key IS NOT NULL DO NOTHING
                   RETURNING id""",
                t.organization_id, t.parent_task_id, t.root_task_id, t.agent_id, t.created_by_type,
                t.created_by_agent_id, t.title[:300], t.description[:20000], t.priority, t.stage,
                json.dumps(t.input_payload or {}), json.dumps(t.origin or {}), list(t.depends_on),
                t.delegation_depth, t.cost_limit_usd, t.max_retries, t.max_runtime_seconds, t.dedupe_key)
            if row is None:
                existing = await c.fetchval(
                    "SELECT id FROM public.tasks WHERE organization_id = $1 AND dedupe_key = $2",
                    t.organization_id, t.dedupe_key)
                return existing, False
            await self._event(c, t.organization_id, row["id"], "created", None, "QUEUED",
                              "agent" if t.created_by_agent_id else t.created_by_type, t.created_by_agent_id,
                              {"stage": t.stage, "title": t.title[:300]})
            return row["id"], True

        if conn is not None:
            return await _do(conn)
        async with self.pool.acquire() as c, c.transaction():
            return await _do(c)

    async def claim(self, task_id: UUID) -> Task | None:
        """QUEUED -> IN_PROGRESS for one worker. None if not claimable (already running, finished, waiting on
        dependencies, backing off, or out of executions)."""
        async with self.pool.acquire() as c, c.transaction():
            row = await c.fetchrow(
                """UPDATE public.tasks t SET status = 'IN_PROGRESS', execution_count = execution_count + 1,
                     started_at = COALESCE(started_at, now()), version = version + 1, not_before = NULL,
                     lease_expires_at = now() + make_interval(secs => max_runtime_seconds + 60)
                   WHERE t.id = $1 AND t.status = 'QUEUED' AND t.stage <> 'wait'
                     AND (t.not_before IS NULL OR t.not_before <= now())
                     AND t.execution_count < t.max_executions
                     AND NOT EXISTS (SELECT 1 FROM public.tasks d WHERE d.id = ANY(t.depends_on) AND d.status <> 'COMPLETED')
                   RETURNING t.id""", task_id)
            if row is None:
                return None
            task = await self.get(task_id, c)
            await self._event(c, task.organization_id, task_id, "status_changed", "QUEUED", "IN_PROGRESS", "system",
                              None, {"stage": task.stage, "execution": task.execution_count})
            return task

    async def transition(self, task: Task, to_status: str, *, event: str = "status_changed", detail: dict | None = None,
                         stage: str | None = None, output: dict | None = None, error: str | None = None,
                         not_before_s: float | None = None, bump_retry: bool = False, from_status: str | None = None,
                         actor_type: str = "system", actor_id: UUID | None = None) -> bool:
        """Guarded update from the task's current (status, version). False if someone else changed it first
        (e.g. it was cancelled while running)."""
        expected = from_status or task.status
        async with self.pool.acquire() as c, c.transaction():
            row = await c.fetchrow(
                """UPDATE public.tasks SET status = $3::public.task_status, version = version + 1,
                     stage = COALESCE($4, stage), output_payload = COALESCE($5::jsonb, output_payload),
                     error = $6, retry_count = retry_count + $7,
                     not_before = CASE WHEN $8::float8 IS NULL THEN NULL ELSE now() + make_interval(secs => $8::float8) END,
                     lease_expires_at = NULL,
                     completed_at = CASE WHEN $3::text IN ('COMPLETED','FAILED','CANCELLED') THEN now() ELSE NULL END
                   WHERE id = $1 AND status = $2::public.task_status AND version = $9
                   RETURNING id""",
                task.id, expected, to_status, stage, json.dumps(output) if output is not None else None,
                error[:5000] if error else None, 1 if bump_retry else 0, not_before_s, task.version)
            if row is None:
                return False
            await self._event(c, task.organization_id, task.id, event, expected, to_status, actor_type, actor_id,
                              detail or {})
            return True

    async def requeue(self, task: Task, actor_type: str = "user") -> bool:
        """Manual retry: back to QUEUED with a fresh retry allowance (bounded by the max_executions CHECK)."""
        async with self.pool.acquire() as c, c.transaction():
            row = await c.fetchrow(
                """UPDATE public.tasks SET status = 'QUEUED', version = version + 1, error = NULL, not_before = NULL,
                     retry_count = 0, completed_at = NULL,
                     max_executions = LEAST(50, GREATEST(max_executions, execution_count + max_retries + 1))
                   WHERE id = $1 AND status = $2::public.task_status AND version = $3 RETURNING id""",
                task.id, task.status, task.version)
            if row is None:
                return False
            await self._event(c, task.organization_id, task.id, "manual_retry", task.status, "QUEUED", actor_type, None,
                              {"previous_error": (task.error or "")[:500]})
            return True

    async def resume_parent(self, parent_id: UUID) -> bool:
        """wait -> QUEUED/consolidate, exactly once even if several children settle at the same moment."""
        async with self.pool.acquire() as c, c.transaction():
            row = await c.fetchrow(
                """UPDATE public.tasks p SET status = 'QUEUED', stage = 'consolidate', version = version + 1
                   WHERE p.id = $1 AND p.status = 'IN_PROGRESS' AND p.stage = 'wait'
                     AND NOT EXISTS (SELECT 1 FROM public.tasks ch WHERE ch.parent_task_id = p.id
                                     AND ch.status NOT IN ('COMPLETED','FAILED','CANCELLED','BLOCKED'))
                   RETURNING p.organization_id""", parent_id)
            if row is None:
                return False
            await self._event(c, row["organization_id"], parent_id, "subtasks_settled", "IN_PROGRESS", "QUEUED",
                              "system", None, {"stage": "consolidate"})
            return True

    async def cancel_dependents(self, task: Task, reason: str) -> list[UUID]:
        """Queued siblings that depend (directly or transitively) on a task that will never complete."""
        cancelled: list[UUID] = []
        frontier = [task.id]
        while frontier:
            async with self.pool.acquire() as c, c.transaction():
                rows = await c.fetch(
                    """UPDATE public.tasks SET status = 'CANCELLED', version = version + 1, completed_at = now(),
                         error = $3
                       WHERE parent_task_id IS NOT DISTINCT FROM $1 AND depends_on && $2::uuid[] AND status = 'QUEUED'
                       RETURNING id, organization_id""", task.parent_task_id, frontier, reason[:5000])
                for r in rows:
                    await self._event(c, r["organization_id"], r["id"], "dependency_failed", "QUEUED", "CANCELLED",
                                      "system", None, {"reason": reason[:500]})
            frontier = [r["id"] for r in rows]
            cancelled += frontier
        return cancelled

    async def cancel_tree(self, task_id: UUID, actor_type: str, reason: str) -> list[UUID]:
        """Cancel a task and every unfinished descendant. Running work is discarded when it finishes because its
        version no longer matches."""
        async with self.pool.acquire() as c, c.transaction():
            rows = await c.fetch(
                """WITH RECURSIVE tree AS (
                     SELECT id FROM public.tasks WHERE id = $1
                     UNION ALL SELECT t.id FROM public.tasks t JOIN tree ON t.parent_task_id = tree.id)
                   UPDATE public.tasks t SET status = 'CANCELLED', version = version + 1, completed_at = now(),
                     lease_expires_at = NULL, error = $2
                   FROM tree WHERE t.id = tree.id AND t.status NOT IN ('COMPLETED','FAILED','CANCELLED')
                   RETURNING t.id, t.organization_id""",
                task_id, reason[:5000])
            for r in rows:
                await self._event(c, r["organization_id"], r["id"], "cancelled", None, "CANCELLED", actor_type, None,
                                  {"reason": reason[:500]})
            return [r["id"] for r in rows]

    async def due_for_enqueue(self, stale_after_s: int = 120, limit: int = 100) -> list[UUID]:
        """Queued tasks whose backoff has passed, or whose queue message may have been lost. Marks them so the
        next sweep does not pick them again immediately."""
        rows = await self.pool.fetch(
            """UPDATE public.tasks t SET not_before = NULL, updated_at = now()
               WHERE t.id IN (
                 SELECT id FROM public.tasks q
                 WHERE q.status = 'QUEUED' AND q.stage <> 'wait'
                   AND ((q.not_before IS NOT NULL AND q.not_before <= now())
                        OR (q.not_before IS NULL AND q.updated_at < now() - make_interval(secs => $1)))
                   AND NOT EXISTS (SELECT 1 FROM public.tasks d WHERE d.id = ANY(q.depends_on) AND d.status <> 'COMPLETED')
                 ORDER BY q.updated_at LIMIT $2 FOR UPDATE SKIP LOCKED)
               RETURNING t.id""", stale_after_s, limit)
        return [r["id"] for r in rows]

    async def expired_leases(self, limit: int = 50) -> list[Task]:
        rows = await self.pool.fetch(
            f"""SELECT {_COLUMNS} FROM public.tasks t LEFT JOIN public.agents a ON a.id = t.assigned_agent_id
                WHERE t.status = 'IN_PROGRESS' AND t.stage <> 'wait' AND t.lease_expires_at < now()
                ORDER BY t.lease_expires_at LIMIT $1""", limit)
        return [Task.from_row(r) for r in rows]

    async def ready_dependents(self, task: Task) -> list[UUID]:
        rows = await self.pool.fetch(
            """SELECT t.id FROM public.tasks t
               WHERE t.parent_task_id IS NOT DISTINCT FROM $1 AND $2 = ANY(t.depends_on) AND t.status = 'QUEUED'
                 AND NOT EXISTS (SELECT 1 FROM public.tasks d WHERE d.id = ANY(t.depends_on) AND d.status <> 'COMPLETED')""",
            task.parent_task_id, task.id)
        return [r["id"] for r in rows]

    async def add_event(self, task: Task, event: str, detail: dict, actor_type: str = "system",
                        actor_id: UUID | None = None) -> None:
        async with self.pool.acquire() as c:
            await self._event(c, task.organization_id, task.id, event, None, None, actor_type, actor_id, detail)

    @staticmethod
    async def _event(c, org, task_id, event, from_s, to_s, actor_type, actor_id, detail) -> None:
        await c.execute(
            """INSERT INTO public.task_events (organization_id, task_id, event_type, from_status, to_status,
                 actor_type, actor_id, detail)
               VALUES ($1,$2,$3,$4::public.task_status,$5::public.task_status,$6::public.actor_type,$7,$8::jsonb)""",
            org, task_id, event, from_s, to_s, actor_type, actor_id, json.dumps(detail, default=str))
