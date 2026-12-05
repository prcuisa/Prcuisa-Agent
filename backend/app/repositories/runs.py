from __future__ import annotations

from datetime import datetime
from uuid import UUID

import asyncpg


class RunRepository:
    def __init__(self, pool: asyncpg.Pool):
        self._pool = pool

    async def start(self, organization_id: UUID, agent_id: UUID, runtime: str, *, task_id: UUID | None = None,
                    session_id: UUID | None = None, request_id: str | None = None) -> UUID:
        async with self._pool.acquire() as conn:
            return await conn.fetchval(
                """INSERT INTO public.agent_runs (organization_id, agent_id, task_id, session_id, runtime, request_id)
                   VALUES ($1,$2,$3,$4,$5,$6) RETURNING id""",
                organization_id, agent_id, task_id, session_id, runtime, request_id)

    async def finish(self, run_id: UUID, status: str, *, runtime: str, duration_ms: int, error: str | None = None) -> None:
        async with self._pool.acquire() as conn:
            await conn.execute(
                """UPDATE public.agent_runs SET status = $2::public.run_status, runtime = $3, finished_at = now(),
                          duration_ms = $4, error = $5 WHERE id = $1""",
                run_id, status, runtime, duration_ms, (error or None) and error[:2000])

    async def count_since(self, agent_id: UUID, since: datetime) -> int:
        async with self._pool.acquire() as conn:
            return await conn.fetchval(
                "SELECT count(*) FROM public.agent_runs WHERE agent_id = $1 AND started_at >= $2", agent_id, since)

    async def touch_agent(self, agent_id: UUID) -> None:
        async with self._pool.acquire() as conn:
            await conn.execute("UPDATE public.agents SET last_active_at = now() WHERE id = $1", agent_id)
