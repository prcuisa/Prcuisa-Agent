"""Memory (brief §8): agent-private, company-wide and task-scoped memories with traceability.

Reads and writes are checked against the agent's tool grants:
  memory.agent  write -> may store its own private memories (every agent has it)
  memory.company read/write -> company-wide memory (Arthur only by default)
Private memory of another agent is visible only when that memory lists the reader in shared_with_agent_ids.
Retrieval is Postgres full-text search (no embeddings: pgvector waits until an embedding model is chosen)."""
from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

import asyncpg

from app.agents.definitions import AgentDefinition


class MemoryPermissionDenied(PermissionError):
    pass


@dataclass(frozen=True)
class MemoryRecord:
    id: UUID
    scope: str
    memory_type: str
    content: str
    importance: int


def has_grant(d: AgentDefinition, tool: str, access: str) -> bool:
    return any(g.tool == tool and g.access == access for g in d.tools)


class MemoryService:
    def __init__(self, pool: asyncpg.Pool):
        self._pool = pool

    async def write(self, *, organization_id: UUID, author: AgentDefinition, author_id: UUID, scope: str,
                    memory_type: str, content: str, importance: int = 3, task_id: UUID | None = None) -> UUID:
        if scope == "agent" and not has_grant(author, "memory.agent", "write"):
            raise MemoryPermissionDenied(f"{author.slug} may not write agent memory")
        if scope == "company" and not has_grant(author, "memory.company", "write"):
            raise MemoryPermissionDenied(f"{author.slug} may not write company memory")
        if scope not in ("agent", "company", "task"):
            raise ValueError(f"unknown memory scope {scope}")
        return await self._pool.fetchval(
            """INSERT INTO public.memories (organization_id, scope, agent_id, task_id, memory_type, content, importance,
                 source_type, source_agent_id, source_task_id)
               VALUES ($1, $2::public.memory_scope, $3, $4, $5, $6, $7, 'agent', $8, $9) RETURNING id""",
            organization_id, scope, author_id if scope == "agent" else None, task_id if scope == "task" else None,
            memory_type, content[:20000], min(5, max(1, importance)), author_id, task_id)

    async def retrieve(self, *, organization_id: UUID, reader: AgentDefinition, reader_id: UUID, query: str,
                       task_ids: list[UUID] | None = None, limit: int = 8) -> list[MemoryRecord]:
        company = has_grant(reader, "memory.company", "read")
        rows = await self._pool.fetch(
            """WITH q AS (SELECT websearch_to_tsquery('simple', $3) AS q)
               SELECT m.id, m.scope::text AS scope, m.memory_type, m.content, m.importance
               FROM public.memories m, q
               WHERE m.organization_id = $1 AND (m.expires_at IS NULL OR m.expires_at > now())
                 AND ((m.scope = 'agent' AND (m.agent_id = $2 OR $2 = ANY(m.shared_with_agent_ids)))
                      OR (m.scope = 'company' AND $4)
                      OR (m.scope = 'task' AND m.task_id = ANY($5::uuid[])))
               ORDER BY (m.search_vector @@ q.q) DESC, ts_rank(m.search_vector, q.q) DESC, m.importance DESC,
                        m.created_at DESC
               LIMIT $6""",
            organization_id, reader_id, query[:2000], company, task_ids or [], limit)
        return [MemoryRecord(**dict(r)) for r in rows]
