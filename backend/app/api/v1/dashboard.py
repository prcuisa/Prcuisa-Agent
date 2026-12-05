"""Agent Studio API (/api/v1). Reads need an organization member; writes need owner/admin with MFA and are
audited. Every response is computed from the database at request time."""
from __future__ import annotations

import asyncio
import json
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.agents.definitions import compose_system_prompt
from app.api.auth import Principal, get_principal, require_admin_read, require_writer
from app.config import Settings, get_settings
from app.core.container import tier_models
from app.models.budget import period_starts
from app.repositories.audit import AuditEvent, PgAuditSink
from app.repositories.dashboard import DashboardRepository

router = APIRouter(prefix="/api/v1", tags=["dashboard"])

TASK_STATUSES = ("QUEUED", "ASSIGNED", "IN_PROGRESS", "BLOCKED", "REVIEW", "COMPLETED", "FAILED", "CANCELLED")
APPROVAL_STATUSES = ("PENDING", "APPROVED", "REJECTED", "EXPIRED")


def repo(request: Request) -> DashboardRepository:
    pool = request.app.state.pool
    if pool is None:
        raise HTTPException(503, "database not configured")
    return DashboardRepository(pool)


def engine(request: Request):
    eng = getattr(request.app.state, "engine", None)
    if eng is None:
        raise HTTPException(503, "task engine unavailable (database not configured)")
    return eng


async def audit(request: Request, p: Principal, action: str, result: str, target_type: str, target_id: str,
                detail: dict | None = None, **kw) -> None:
    await PgAuditSink(request.app.state.pool).write(AuditEvent(
        organization_id=p.organization_id, actor_type="user", actor_id=p.user_id, action=action, result=result,
        target_type=target_type, target_id=target_id, detail={"via": "dashboard", **(detail or {})}, **kw))


# ================================================================ reads
@router.get("/me")
async def me(p: Principal = Depends(get_principal), s: Settings = Depends(get_settings)) -> dict:
    return {"user_id": p.user_id, "email": p.email, "role": p.role, "mfa": p.mfa,
            "can_write": p.role in ("owner", "admin") and (p.mfa or not s.require_mfa_for_writes),
            "mfa_required_for_writes": s.require_mfa_for_writes}


@router.get("/overview")
async def overview(request: Request, p: Principal = Depends(get_principal), s: Settings = Depends(get_settings)) -> dict:
    day, month = period_starts(s.timezone)
    data = await repo(request).overview(p.organization_id, day, month)
    eng = getattr(request.app.state, "engine", None)
    data.update(org_daily_budget_usd=s.org_daily_budget_usd, org_monthly_budget_usd=s.org_monthly_budget_usd,
                task_engine_running=bool(eng and eng.can_run))
    return data


@router.get("/agents")
async def agents(request: Request, p: Principal = Depends(get_principal), s: Settings = Depends(get_settings)) -> list[dict]:
    day, month = period_starts(s.timezone)
    tiers = tier_models(s)
    rows = await repo(request).agents(p.organization_id, day, month)
    for r in rows:
        r["model_id"] = r["model_id_override"] or tiers[r["tier"]]
    return rows


@router.get("/agents/{slug}")
async def agent_detail(slug: str, request: Request, p: Principal = Depends(get_principal),
                       s: Settings = Depends(get_settings)) -> dict:
    defs = request.app.state.agent_definitions
    if slug not in defs:
        raise HTTPException(404, "agent not found")
    d = defs[slug]
    rows = [r for r in await agents(request, p, s) if r["slug"] == slug]
    if not rows:
        raise HTTPException(404, "agent not found")
    a = rows[0]
    r = repo(request)
    a.update(
        summary=d.summary, outputs=list(d.outputs), delegate_to=list(d.delegate_to), hermes_toolsets=list(d.hermes_toolsets),
        system_prompt=compose_system_prompt(s.agents_dir, slug, await request.app.state.pool.fetchval(
            "SELECT system_prompt_override FROM agents WHERE id = $1", a["id"])),
        prompt_overridden=bool(await request.app.state.pool.fetchval(
            "SELECT system_prompt_override IS NOT NULL FROM agents WHERE id = $1", a["id"])),
        permissions=await r.agent_permissions(a["id"]),
        recent_runs=await r.agent_runs(a["id"]),
        schedules=[x for x in await r.schedules(p.organization_id) if x["agent_slug"] == slug])
    return a


@router.get("/conversations")
async def conversations(request: Request, agent: str | None = None, p: Principal = Depends(get_principal)) -> list[dict]:
    return await repo(request).sessions(p.organization_id, agent)


@router.get("/conversations/{session_id}")
async def conversation(session_id: UUID, request: Request, p: Principal = Depends(get_principal)) -> list[dict]:
    msgs = await repo(request).session_messages(p.organization_id, session_id)
    if msgs is None:
        raise HTTPException(404, "conversation not found")
    return msgs


@router.get("/tasks")
async def tasks(request: Request, status: str | None = None, agent: str | None = None, roots_only: bool = False,
                p: Principal = Depends(get_principal)) -> list[dict]:
    if status is not None and status not in TASK_STATUSES:
        raise HTTPException(422, "unknown status")
    return await repo(request).tasks(p.organization_id, status=status, agent_slug=agent, roots_only=roots_only)


@router.get("/tasks/{task_id}")
async def task(task_id: UUID, request: Request, p: Principal = Depends(get_principal)) -> dict:
    t = await repo(request).task_detail(p.organization_id, task_id)
    if t is None:
        raise HTTPException(404, "task not found")
    return t


@router.get("/approvals")
async def approvals(request: Request, status: str | None = None, p: Principal = Depends(get_principal)) -> list[dict]:
    if status is not None and status not in APPROVAL_STATUSES:
        raise HTTPException(422, "unknown status")
    return await repo(request).approvals(p.organization_id, status)


@router.get("/workflows")
async def workflows(request: Request, p: Principal = Depends(get_principal), s: Settings = Depends(get_settings)) -> dict:
    from app.core import redis as redis_core
    from app.orchestration.scheduler import scheduler_alive
    client = redis_core.get_redis()
    return {"schedules": await repo(request).schedules(p.organization_id),
            # true only while a worker's scheduler has ticked recently (Redis heartbeat)
            "scheduler_running": await scheduler_alive(client),
            "n8n_configured": bool(s.n8n_base_url and s.n8n_webhook_secret)}


@router.get("/knowledge")
async def knowledge(request: Request, q: str | None = Query(default=None, max_length=200),
                    p: Principal = Depends(get_principal)) -> dict:
    return await repo(request).knowledge(p.organization_id, q.strip() if q and q.strip() else None)


@router.get("/analytics")
async def analytics(request: Request, days: int = Query(default=30, ge=1, le=365),
                    p: Principal = Depends(get_principal)) -> dict:
    return await repo(request).analytics(p.organization_id, datetime.now(UTC) - timedelta(days=days))


@router.get("/costs")
async def costs(request: Request, days: int = Query(default=30, ge=1, le=365), p: Principal = Depends(get_principal),
                s: Settings = Depends(get_settings)) -> dict:
    r = repo(request)
    data = await r.costs(p.organization_id, datetime.now(UTC) - timedelta(days=days))
    day, month = period_starts(s.timezone)
    ov = await r.overview(p.organization_id, day, month)
    data.update(spend_today_usd=ov["spend_today_usd"], spend_month_usd=ov["spend_month_usd"],
                org_daily_budget_usd=s.org_daily_budget_usd, org_monthly_budget_usd=s.org_monthly_budget_usd,
                agents=[{k: a[k] for k in ("slug", "name", "spend_today_usd", "spend_month_usd", "daily_budget_usd",
                                           "monthly_budget_usd")} for a in await r.agents(p.organization_id, day, month)])
    return data


@router.get("/settings")
async def settings_view(request: Request, p: Principal = Depends(get_principal), s: Settings = Depends(get_settings)) -> dict:
    r = repo(request)
    return {"organization": await r.organization(p.organization_id), "members": await r.members(p.organization_id),
            "model_tiers": tier_models(s),
            "effort": {"strong": s.model_effort_strong, "default": s.model_effort_default,
                       "lightweight": s.model_effort_lightweight},
            "budgets": {"org_daily_usd": s.org_daily_budget_usd, "org_monthly_usd": s.org_monthly_budget_usd,
                        "task_tree_usd": s.task_tree_cost_limit_usd, "subtask_usd": s.task_subtask_cost_limit_usd},
            "security": {"require_mfa_for_writes": s.require_mfa_for_writes,
                         "hermes_workspace_tools": s.hermes_allow_workspace_tools,
                         "telegram_ceo_configured": s.telegram_ceo_user_id is not None}}


@router.get("/alerts")
async def alerts(request: Request, p: Principal = Depends(get_principal)) -> dict:
    """Monitoring alerts (open first, then recently resolved). Evaluated by the worker's monitor."""
    return await repo(request).alerts(p.organization_id)


@router.get("/audit")
async def audit_log(request: Request, p: Principal = Depends(require_admin_read)) -> list[dict]:
    return await repo(request).audit(p.organization_id)


# ================================================================ writes
class NewTaskBody(BaseModel):
    request: str = Field(min_length=3, max_length=8000)
    agent: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]{1,31}$")


@router.post("/tasks", status_code=201)
async def create_task(body: NewTaskBody, request: Request, p: Principal = Depends(require_writer)) -> dict:
    eng = engine(request)
    if not eng.can_run:
        raise HTTPException(503, "tasks cannot run: the AI model provider is not configured")
    if body.agent is not None and body.agent not in request.app.state.agent_definitions:
        raise HTTPException(422, "unknown agent")
    task_id, _ = await eng.submit(body.request.strip(), agent_slug=body.agent,
                                  origin={"channel": "dashboard", "user_id": str(p.user_id)})
    await audit(request, p, "task.create", "success", "task", str(task_id), task_id=task_id)
    return {"id": task_id}


@router.post("/tasks/{task_id}/cancel")
async def cancel_task(task_id: UUID, request: Request, p: Principal = Depends(require_writer)) -> dict:
    eng = engine(request)
    t = await eng.repo.get(task_id)
    if t is None or t.organization_id != p.organization_id:
        raise HTTPException(404, "task not found")
    ids = await eng.cancel(task_id, actor="user", reason=f"cancelled from the dashboard by {p.email or p.user_id}")
    await audit(request, p, "task.cancel", "success" if ids else "failure", "task", str(task_id),
                {"cancelled": len(ids)}, task_id=task_id)
    return {"cancelled": len(ids)}


@router.post("/tasks/{task_id}/retry")
async def retry_task(task_id: UUID, request: Request, p: Principal = Depends(require_writer)) -> dict:
    eng = engine(request)
    t = await eng.repo.get(task_id)
    if t is None or t.organization_id != p.organization_id:
        raise HTTPException(404, "task not found")
    ok = await eng.retry(task_id, actor="user")
    if not ok:
        raise HTTPException(409, "only failed or blocked tasks can be retried (and subtasks only while their parent waits)")
    return {"retried": True, "will_run": eng.can_run}


class DecisionBody(BaseModel):
    decision: Literal["approve", "reject"]
    note: str | None = Field(default=None, max_length=2000)


@router.post("/approvals/{approval_id}/decide")
async def decide(approval_id: UUID, body: DecisionBody, request: Request, p: Principal = Depends(require_writer)) -> dict:
    eng = engine(request)
    owner = await request.app.state.pool.fetchval(
        "SELECT organization_id FROM approvals WHERE id = $1", approval_id)
    if owner != p.organization_id:
        raise HTTPException(404, "approval not found")
    decided = await eng.approvals.decide(approval_id=approval_id, approve=body.decision == "approve",
                                         user_id=p.user_id, note=body.note)
    await audit(request, p, f"approval.{body.decision}", "success" if decided else "failure", "approval",
                str(approval_id))
    if decided is None:
        raise HTTPException(409, "approval is no longer pending (already decided or expired)")
    return {"status": decided.status, "executed": False}


class AgentPatch(BaseModel):
    status: Literal["idle", "paused"] | None = None
    daily_budget_usd: Decimal | None = Field(default=None, ge=0, le=1000)
    monthly_budget_usd: Decimal | None = Field(default=None, ge=0, le=20000)
    daily_run_limit: int | None = Field(default=None, ge=0, le=10000)


@router.patch("/agents/{slug}")
async def patch_agent(slug: str, body: AgentPatch, request: Request, p: Principal = Depends(require_writer)) -> dict:
    changes = body.model_dump(exclude_none=True)
    if not changes:
        raise HTTPException(422, "nothing to change")
    pool = request.app.state.pool
    row = await pool.fetchrow(
        """UPDATE agents SET status = COALESCE($3::public.agent_status, status),
             daily_budget_usd = COALESCE($4, daily_budget_usd), monthly_budget_usd = COALESCE($5, monthly_budget_usd),
             daily_run_limit = COALESCE($6, daily_run_limit), config_version = config_version + 1
           WHERE organization_id = $1 AND slug = $2
             AND COALESCE($5, monthly_budget_usd) >= COALESCE($4, daily_budget_usd)
           RETURNING id, status::text AS status, daily_budget_usd, monthly_budget_usd, daily_run_limit""",
        p.organization_id, slug, body.status, body.daily_budget_usd, body.monthly_budget_usd, body.daily_run_limit)
    if row is None:
        exists = await pool.fetchval("SELECT 1 FROM agents WHERE organization_id=$1 AND slug=$2", p.organization_id, slug)
        raise HTTPException(404 if not exists else 422,
                            "agent not found" if not exists else "monthly budget must be at least the daily budget")
    await audit(request, p, "agent.update", "success", "agent", slug, {k: str(v) for k, v in changes.items()},
                agent_id=row["id"])
    return dict(row)


class SchedulePatch(BaseModel):
    enabled: bool | None = None
    cron_expression: str | None = Field(default=None, min_length=9, max_length=100, pattern=r"^[0-9*/,\- ]+$")
    max_cost_usd: Decimal | None = Field(default=None, ge=0, le=100)


@router.patch("/schedules/{schedule_id}")
async def patch_schedule(schedule_id: UUID, body: SchedulePatch, request: Request,
                         p: Principal = Depends(require_writer)) -> dict:
    from app.orchestration.cron import CronError
    from app.orchestration.scheduler import validate_cron
    changes = body.model_dump(exclude_none=True)
    if not changes:
        raise HTTPException(422, "nothing to change")
    pool = request.app.state.pool
    cur = await pool.fetchrow("SELECT cron_expression, timezone FROM scheduled_jobs WHERE id=$1 AND organization_id=$2",
                              schedule_id, p.organization_id)
    if cur is None:
        raise HTTPException(404, "schedule not found")
    try:
        next_run = validate_cron(body.cron_expression or cur["cron_expression"], cur["timezone"])
    except CronError as exc:
        raise HTTPException(422, f"invalid schedule: {exc}") from exc
    # next_run_at is reset; the scheduler sets it to the next matching time on its next tick (no immediate fire).
    row = await pool.fetchrow(
        """UPDATE scheduled_jobs SET enabled = COALESCE($3, enabled), cron_expression = COALESCE($4, cron_expression),
             max_cost_usd = COALESCE($5, max_cost_usd), next_run_at = NULL, last_error = NULL
           WHERE id = $1 AND organization_id = $2
           RETURNING id, name, enabled, cron_expression, timezone, max_cost_usd, agent_id""",
        schedule_id, p.organization_id, body.enabled, body.cron_expression, body.max_cost_usd)
    await audit(request, p, "schedule.update", "success", "schedule", str(schedule_id),
                {k: str(v) for k, v in changes.items()}, agent_id=row["agent_id"])
    out = dict(row)
    out.pop("agent_id")
    out["next_run_preview"] = next_run if row["enabled"] else None
    return out


# ================================================================ realtime (server-sent events)
@router.get("/events")
async def events(request: Request, p: Principal = Depends(get_principal)) -> StreamingResponse:
    """Change notifications (task events, approvals, agent updates) for the dashboard to refresh. Polls the
    database every 2 s per connection; the stream ends when the caller's token expires (the client reconnects
    with a fresh token)."""
    r = repo(request)

    async def gen():
        since = await request.app.state.pool.fetchval("SELECT now()")
        last_beat = time.monotonic()
        yield "retry: 3000\n\n"
        while not await request.is_disconnected() and time.time() < p.expires_at:
            rows = await r.recent_events(p.organization_id, since)
            for row in rows:
                since = max(since, row["at"])
                yield f"event: change\ndata: {json.dumps(row, default=str)}\n\n"
            if time.monotonic() - last_beat > 15:
                last_beat = time.monotonic()
                yield ": keep-alive\n\n"
            await asyncio.sleep(2)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
