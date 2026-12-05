"""Per-agent conversation sessions. Isolation is structural: a session is keyed by (agent, channel, chat),
and every read filters by BOTH agent_id and session_id, backed by a composite FK in the schema."""
from __future__ import annotations

import json
from uuid import UUID

import asyncpg

from app.models.types import Message


class SessionRepository:
    def __init__(self, pool: asyncpg.Pool):
        self._pool = pool

    async def get_or_create(self, organization_id: UUID, agent_id: UUID, external_chat_id: str,
                            channel: str = "telegram", user_id: UUID | None = None) -> UUID:
        async with self._pool.acquire() as conn:
            return await conn.fetchval(
                """INSERT INTO public.agent_sessions (organization_id, agent_id, channel, external_chat_id, user_id)
                   VALUES ($1, $2, $3::public.channel_type, $4, $5)
                   ON CONFLICT (agent_id, channel, external_chat_id)
                   DO UPDATE SET last_message_at = public.agent_sessions.last_message_at
                   RETURNING id""",
                organization_id, agent_id, channel, external_chat_id, user_id)

    async def append(self, organization_id: UUID, agent_id: UUID, session_id: UUID, role: str, content: str,
                     task_id: UUID | None = None, external_message_id: str | None = None,
                     metadata: dict | None = None) -> UUID:
        async with self._pool.acquire() as conn, conn.transaction():
            mid = await conn.fetchval(
                """INSERT INTO public.agent_messages (organization_id, agent_id, session_id, task_id, role, content,
                                                      external_message_id, metadata, created_at)
                   VALUES ($1,$2,$3,$4,$5::public.message_role,$6,$7,$8::jsonb, clock_timestamp()) RETURNING id""",
                organization_id, agent_id, session_id, task_id, role, content, external_message_id,
                json.dumps(metadata or {}))
            await conn.execute("UPDATE public.agent_sessions SET last_message_at = now() WHERE id = $1 AND agent_id = $2",
                               session_id, agent_id)
        return mid

    async def history(self, agent_id: UUID, session_id: UUID, *, limit: int = 20,
                      max_chars: int = 60_000) -> tuple[Message, ...]:
        """Most recent user/assistant turns, oldest first, bounded by count and size.
        Always starts with a user message (the Messages API requires it)."""
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                """SELECT role::text, content FROM public.agent_messages
                   WHERE agent_id = $1 AND session_id = $2 AND role IN ('user','assistant')
                   ORDER BY created_at DESC, id DESC LIMIT $3""", agent_id, session_id, limit)
        out: list[Message] = []
        total = 0
        for r in rows:
            total += len(r["content"])
            if total > max_chars:
                break
            out.append(Message(r["role"], r["content"]))
        out.reverse()
        while out and out[0].role != "user":
            out.pop(0)
        # Collapse accidental consecutive same-role turns (e.g. a failed reply) to keep alternation valid.
        merged: list[Message] = []
        for m in out:
            if merged and merged[-1].role == m.role:
                merged[-1] = Message(m.role, merged[-1].content + "\n\n" + m.content)
            else:
                merged.append(m)
        return tuple(merged)
