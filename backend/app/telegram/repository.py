"""Telegram persistence: update de-duplication and channel/session bookkeeping."""
from __future__ import annotations

from uuid import UUID

import asyncpg


class TelegramRepository:
    def __init__(self, pool: asyncpg.Pool):
        self._pool = pool

    async def organization_id(self, slug: str) -> UUID | None:
        return await self._pool.fetchval("SELECT id FROM public.organizations WHERE slug = $1", slug)

    async def agent_ids(self, organization_id: UUID) -> dict[str, UUID]:
        rows = await self._pool.fetch("SELECT slug, id FROM public.agents WHERE organization_id = $1", organization_id)
        return {r["slug"]: r["id"] for r in rows}

    async def claim_update(self, organization_id: UUID, agent_id: UUID, update_id: int) -> bool:
        """True the first time this (bot, update_id) is seen. Telegram retries deliveries, so this is the
        idempotency key for everything that follows."""
        return await self._pool.fetchval(
            """INSERT INTO public.telegram_updates (organization_id, agent_id, update_id) VALUES ($1, $2, $3)
               ON CONFLICT (agent_id, update_id) DO NOTHING RETURNING true""",
            organization_id, agent_id, update_id) is True

    async def is_processed(self, agent_id: UUID, update_id: int) -> bool:
        return bool(await self._pool.fetchval(
            "SELECT processed_at IS NOT NULL FROM public.telegram_updates WHERE agent_id = $1 AND update_id = $2",
            agent_id, update_id))

    async def mark_processed(self, agent_id: UUID, update_id: int) -> None:
        await self._pool.execute(
            "UPDATE public.telegram_updates SET processed_at = now() WHERE agent_id = $1 AND update_id = $2",
            agent_id, update_id)

    async def archive_session(self, agent_id: UUID, external_chat_id: str) -> bool:
        """/reset: rename the current session's key so the next message opens a fresh one. History is kept."""
        res = await self._pool.execute(
            """UPDATE public.agent_sessions
               SET external_chat_id = external_chat_id || '#archived-' || to_char(clock_timestamp(), 'YYYYMMDDHH24MISSUS')
               WHERE agent_id = $1 AND channel = 'telegram' AND external_chat_id = $2""",
            agent_id, external_chat_id)
        return res.endswith(" 1")

    async def set_agent_status(self, agent_id: UUID, status: str) -> None:
        await self._pool.execute("UPDATE public.agents SET status = $2::public.agent_status WHERE id = $1",
                                 agent_id, status)

    async def spend_today(self, agent_id: UUID, day_start) -> tuple[int, str]:
        row = await self._pool.fetchrow(
            """SELECT count(*) AS calls, COALESCE(sum(estimated_cost_usd), 0)::text AS cost
               FROM public.model_usage WHERE agent_id = $1 AND created_at >= $2""", agent_id, day_start)
        return row["calls"], row["cost"]

    async def record_channel_check(self, agent_id: UUID, status: str, bot_username: str | None,
                                   error: str | None) -> None:
        await self._pool.execute(
            """UPDATE public.agent_channels SET status = $2::public.channel_status, bot_username = COALESCE($3, bot_username),
                 last_checked_at = now(), last_error = $4
               WHERE agent_id = $1 AND channel = 'telegram'""", agent_id, status, bot_username, error)
