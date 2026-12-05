"""Builds the task engine from settings and the Phase 2 services."""
from __future__ import annotations

from decimal import Decimal

import asyncpg

from app.config import Settings
from app.orchestration.approvals import ApprovalService
from app.orchestration.engine import EngineConfig, TaskEngine
from app.orchestration.memory import MemoryService
from app.orchestration.queue import WorkQueue
from app.orchestration.tasks import TaskRepository
from app.repositories.audit import PgAuditSink


async def build_engine(settings: Settings, pool: asyncpg.Pool, services, definitions, queue: WorkQueue | None,
                       notifier=None) -> TaskEngine:
    org = await pool.fetchval("SELECT id FROM public.organizations WHERE slug = $1", settings.organization_slug)
    if org is None:
        raise RuntimeError(f"organization '{settings.organization_slug}' not found; apply the seed migration")
    rows = await pool.fetch("SELECT slug, id FROM public.agents WHERE organization_id = $1", org)
    return TaskEngine(
        repo=TaskRepository(pool), queue=queue, runner=services.runner if services else None,
        sessions=services.sessions if services else None,
        memory=MemoryService(pool), approvals=ApprovalService(pool, ttl_hours=settings.approval_ttl_hours),
        audit=PgAuditSink(pool), definitions=definitions, organization_id=org,
        agent_ids={r["slug"]: r["id"] for r in rows}, notifier=notifier,
        config=EngineConfig(tree_cost_limit_usd=Decimal(str(settings.task_tree_cost_limit_usd)),
                            subtask_cost_limit_usd=Decimal(str(settings.task_subtask_cost_limit_usd)),
                            max_tree_tasks=settings.task_max_tree_tasks, retry_base_s=settings.task_retry_base_s))
