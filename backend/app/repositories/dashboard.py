"""Read models for the Agent Studio dashboard. Every query is scoped to the caller's organization and computed
from real records; nothing here invents or pads numbers."""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any
from uuid import UUID

import asyncpg

OPEN_STATUSES = ("QUEUED", "ASSIGNED", "IN_PROGRESS", "BLOCKED", "REVIEW")


def _row(r: asyncpg.Record | None) -> dict | None:
    if r is None:
        return None
    out = {}
    for k, v in dict(r).items():
        if isinstance(v, str) and k in ("input_payload", "output_payload", "origin", "detail", "metadata",
                                         "action_payload", "execution_result"):
            v = json.loads(v)
        out[k] = v
    return out


def _rows(rs) -> list[dict]:
    return [_row(r) for r in rs]


class DashboardRepository:
    def __init__(self, pool: asyncpg.Pool):
        self.pool = pool

    # ---------------------------------------------------------------- overview
    async def overview(self, org: UUID, day_start: datetime, month_start: datetime) -> dict:
        p = self.pool
        agents = await p.fetch("SELECT status::text AS status, count(*) AS n FROM agents WHERE organization_id=$1 GROUP BY 1", org)
        tasks = await p.fetch(
            """SELECT status::text AS status, count(*) AS n FROM tasks
               WHERE organization_id=$1 AND (status::text = ANY($2::text[]) OR completed_at >= $3) GROUP BY 1""",
            org, list(OPEN_STATUSES), day_start)
        spend = await p.fetchrow(
            """SELECT COALESCE(sum(estimated_cost_usd) FILTER (WHERE created_at >= $2), 0) AS today,
                      COALESCE(sum(estimated_cost_usd), 0) AS month,
                      count(*) FILTER (WHERE created_at >= $2) AS calls_today
               FROM model_usage WHERE organization_id=$1 AND created_at >= $3""", org, day_start, month_start)
        runs = await p.fetchrow(
            """SELECT count(*) AS total, count(*) FILTER (WHERE status='failed') AS failed
               FROM agent_runs WHERE organization_id=$1 AND started_at >= $2""", org, day_start)
        pending = await p.fetchval(
            "SELECT count(*) FROM approvals WHERE organization_id=$1 AND status='PENDING' AND expires_at > now()", org)
        return {"agents": {r["status"]: r["n"] for r in agents}, "tasks": {r["status"]: r["n"] for r in tasks},
                "spend_today_usd": spend["today"], "spend_month_usd": spend["month"],
                "model_calls_today": spend["calls_today"], "runs_today": runs["total"], "runs_failed_today": runs["failed"],
                "pending_approvals": pending}

    # ---------------------------------------------------------------- agents
    async def agents(self, org: UUID, day_start: datetime, month_start: datetime) -> list[dict]:
        rows = await self.pool.fetch(
            """SELECT a.id, a.code, a.slug, a.name, a.position, a.status::text AS status, a.model_tier::text AS tier,
                 a.model_id_override, a.daily_budget_usd, a.monthly_budget_usd, a.daily_run_limit, a.can_delegate,
                 a.last_active_at, c.status::text AS telegram_status, c.bot_username,
                 COALESCE(u.today, 0) AS spend_today_usd, COALESCE(u.month, 0) AS spend_month_usd,
                 COALESCE(r.runs_today, 0) AS runs_today, COALESCE(t.open_tasks, 0) AS open_tasks
               FROM agents a
               LEFT JOIN agent_channels c ON c.agent_id = a.id AND c.channel = 'telegram'
               LEFT JOIN LATERAL (SELECT sum(estimated_cost_usd) FILTER (WHERE created_at >= $2) AS today,
                                         sum(estimated_cost_usd) AS month
                                  FROM model_usage WHERE agent_id = a.id AND created_at >= $3) u ON true
               LEFT JOIN LATERAL (SELECT count(*) AS runs_today FROM agent_runs
                                  WHERE agent_id = a.id AND started_at >= $2) r ON true
               LEFT JOIN LATERAL (SELECT count(*) AS open_tasks FROM tasks
                                  WHERE assigned_agent_id = a.id AND status::text = ANY($4::text[])) t ON true
               WHERE a.organization_id = $1 ORDER BY a.code""", org, day_start, month_start, list(OPEN_STATUSES))
        return _rows(rows)

    async def agent_runs(self, agent_id: UUID, limit: int = 20) -> list[dict]:
        return _rows(await self.pool.fetch(
            """SELECT id, task_id, runtime, status::text AS status, started_at, duration_ms, error, request_id
               FROM agent_runs WHERE agent_id = $1 ORDER BY started_at DESC LIMIT $2""", agent_id, limit))

    async def agent_permissions(self, agent_id: UUID) -> list[dict]:
        return _rows(await self.pool.fetch(
            "SELECT tool, access, requires_approval FROM tool_permissions WHERE agent_id = $1 ORDER BY tool, access",
            agent_id))

    # ---------------------------------------------------------------- conversations
    async def sessions(self, org: UUID, agent_slug: str | None, limit: int = 50) -> list[dict]:
        return _rows(await self.pool.fetch(
            """SELECT s.id, a.slug AS agent_slug, a.name AS agent_name, s.channel::text AS channel, s.external_chat_id,
                 s.started_at, s.last_message_at, (SELECT count(*) FROM agent_messages m WHERE m.session_id = s.id) AS messages
               FROM agent_sessions s JOIN agents a ON a.id = s.agent_id
               WHERE s.organization_id = $1 AND ($2::text IS NULL OR a.slug = $2)
               ORDER BY s.last_message_at DESC NULLS LAST, s.started_at DESC LIMIT $3""", org, agent_slug, limit))

    async def session_messages(self, org: UUID, session_id: UUID, limit: int = 200) -> list[dict] | None:
        owner = await self.pool.fetchval("SELECT 1 FROM agent_sessions WHERE id=$1 AND organization_id=$2", session_id, org)
        if owner is None:
            return None
        return _rows(await self.pool.fetch(
            """SELECT id, role::text AS role, content, task_id, metadata, created_at FROM agent_messages
               WHERE session_id = $1 ORDER BY created_at, id LIMIT $2""", session_id, limit))

    # ---------------------------------------------------------------- tasks
    _TASK = """t.id, t.parent_task_id, t.root_task_id, a.slug AS agent_slug, a.name AS agent_name, t.title,
      t.status::text AS status, t.stage, t.priority::text AS priority, t.delegation_depth, t.retry_count,
      t.execution_count, t.cost_spent_usd, t.cost_limit_usd, t.error, t.created_at, t.started_at, t.completed_at,
      t.origin->>'channel' AS channel,
      (SELECT count(*) FROM tasks c WHERE c.parent_task_id = t.id) AS subtasks"""

    async def tasks(self, org: UUID, *, status: str | None, agent_slug: str | None, roots_only: bool,
                    limit: int = 200) -> list[dict]:
        return _rows(await self.pool.fetch(
            f"""SELECT {self._TASK} FROM tasks t LEFT JOIN agents a ON a.id = t.assigned_agent_id
                WHERE t.organization_id = $1 AND ($2::text IS NULL OR t.status::text = $2)
                  AND ($3::text IS NULL OR a.slug = $3) AND (NOT $4 OR t.parent_task_id IS NULL)
                ORDER BY t.created_at DESC LIMIT $5""", org, status, agent_slug, roots_only, limit))

    async def task_detail(self, org: UUID, task_id: UUID) -> dict | None:
        t = _row(await self.pool.fetchrow(
            f"""SELECT {self._TASK}, t.description, t.input_payload, t.output_payload, t.depends_on, t.max_retries,
                  t.max_executions FROM tasks t LEFT JOIN agents a ON a.id = t.assigned_agent_id
                WHERE t.id = $1 AND t.organization_id = $2""", task_id, org))
        if t is None:
            return None
        t["children"] = _rows(await self.pool.fetch(
            f"""SELECT {self._TASK}, t.depends_on FROM tasks t LEFT JOIN agents a ON a.id = t.assigned_agent_id
                WHERE t.parent_task_id = $1 ORDER BY t.created_at""", task_id))
        t["events"] = _rows(await self.pool.fetch(
            """SELECT event_type, from_status::text AS from_status, to_status::text AS to_status, actor_type::text AS actor_type,
                 detail, created_at FROM task_events WHERE task_id = $1 ORDER BY created_at, id""", task_id))
        t["approvals"] = _rows(await self.pool.fetch(
            "SELECT id, action_type, status::text AS status, summary FROM approvals WHERE task_id = $1 ORDER BY created_at",
            task_id))
        return t

    # ---------------------------------------------------------------- approvals
    async def approvals(self, org: UUID, status: str | None, limit: int = 100) -> list[dict]:
        return _rows(await self.pool.fetch(
            """SELECT ap.id, ap.task_id, a.slug AS agent_slug, a.name AS agent_name, ap.action_type, ap.action_payload,
                 ap.action_hash, ap.summary, ap.risk_level::text AS risk_level, ap.estimated_cost_usd,
                 ap.status::text AS status, ap.decided_at, ap.decision_note, ap.decided_by_user_id,
                 ap.decided_by_telegram_user_id, ap.expires_at, ap.consumed_at, ap.execution_result, ap.created_at
               FROM approvals ap JOIN agents a ON a.id = ap.requested_by_agent_id
               WHERE ap.organization_id = $1 AND ($2::text IS NULL OR ap.status::text = $2)
               ORDER BY ap.created_at DESC LIMIT $3""", org, status, limit))

    # ---------------------------------------------------------------- workflows / knowledge
    async def schedules(self, org: UUID) -> list[dict]:
        return _rows(await self.pool.fetch(
            """SELECT j.id, a.slug AS agent_slug, a.name AS agent_name, j.name, j.cron_expression, j.timezone,
                 j.prompt_template, j.max_cost_usd, j.enabled, j.last_run_at, j.next_run_at, j.last_task_id,
                 j.last_error, j.run_count
               FROM scheduled_jobs j JOIN agents a ON a.id = j.agent_id WHERE j.organization_id = $1
               ORDER BY a.code, j.name""", org))

    async def knowledge(self, org: UUID, q: str | None, limit: int = 100) -> dict:
        docs = await self.pool.fetch(
            """SELECT d.id, d.title, d.category, d.is_approved, d.source_url, a.slug AS owner_agent, d.created_at,
                 left(d.body, 400) AS excerpt
               FROM knowledge_documents d LEFT JOIN agents a ON a.id = d.owner_agent_id
               WHERE d.organization_id = $1 AND ($2::text IS NULL OR d.search_vector @@ websearch_to_tsquery('simple', $2))
               ORDER BY d.created_at DESC LIMIT $3""", org, q, limit)
        mems = await self.pool.fetch(
            """SELECT m.id, m.memory_type, m.content, m.importance, a.slug AS source_agent, m.source_task_id, m.created_at
               FROM memories m LEFT JOIN agents a ON a.id = m.source_agent_id
               WHERE m.organization_id = $1 AND m.scope = 'company' AND (m.expires_at IS NULL OR m.expires_at > now())
                 AND ($2::text IS NULL OR m.search_vector @@ websearch_to_tsquery('simple', $2))
               ORDER BY m.importance DESC, m.created_at DESC LIMIT $3""", org, q, limit)
        return {"documents": _rows(docs), "company_memory": _rows(mems)}

    # ---------------------------------------------------------------- analytics / costs
    async def analytics(self, org: UUID, since: datetime) -> dict:
        per_agent = await self.pool.fetch(
            """SELECT a.slug, a.name,
                 count(t.id) FILTER (WHERE t.status = 'COMPLETED') AS completed,
                 count(t.id) FILTER (WHERE t.status = 'FAILED') AS failed,
                 count(t.id) FILTER (WHERE t.status = 'BLOCKED') AS blocked,
                 count(t.id) FILTER (WHERE t.status = 'CANCELLED') AS cancelled,
                 avg(EXTRACT(EPOCH FROM (t.completed_at - t.started_at))) FILTER (WHERE t.status = 'COMPLETED') AS avg_seconds,
                 COALESCE(sum(t.retry_count), 0) AS retries
               FROM agents a LEFT JOIN tasks t ON t.assigned_agent_id = a.id AND t.created_at >= $2
               WHERE a.organization_id = $1 GROUP BY a.code, a.slug, a.name ORDER BY a.code""", org, since)
        per_day = await self.pool.fetch(
            """SELECT date_trunc('day', completed_at AT TIME ZONE o.timezone)::date AS day,
                 count(*) FILTER (WHERE status = 'COMPLETED') AS completed,
                 count(*) FILTER (WHERE status = 'FAILED') AS failed
               FROM tasks t JOIN organizations o ON o.id = t.organization_id
               WHERE t.organization_id = $1 AND t.completed_at >= $2 GROUP BY 1 ORDER BY 1""", org, since)
        runs = await self.pool.fetchrow(
            """SELECT count(*) AS total, count(*) FILTER (WHERE status = 'succeeded') AS succeeded,
                 percentile_cont(0.5) WITHIN GROUP (ORDER BY duration_ms) AS p50_ms,
                 percentile_cont(0.95) WITHIN GROUP (ORDER BY duration_ms) AS p95_ms
               FROM agent_runs WHERE organization_id = $1 AND started_at >= $2""", org, since)
        return {"per_agent": _rows(per_agent), "per_day": _rows(per_day), "runs": _row(runs)}

    async def costs(self, org: UUID, since: datetime) -> dict:
        per_day = await self.pool.fetch(
            """SELECT date_trunc('day', u.created_at AT TIME ZONE o.timezone)::date AS day, sum(u.estimated_cost_usd) AS cost,
                 sum(u.input_tokens) AS input_tokens, sum(u.output_tokens) AS output_tokens, count(*) AS calls
               FROM model_usage u JOIN organizations o ON o.id = u.organization_id
               WHERE u.organization_id = $1 AND u.created_at >= $2 GROUP BY 1 ORDER BY 1""", org, since)
        per_model = await self.pool.fetch(
            """SELECT model_id, tier::text AS tier, sum(estimated_cost_usd) AS cost, sum(input_tokens) AS input_tokens,
                 sum(output_tokens) AS output_tokens, sum(cache_read_tokens) AS cache_read_tokens, count(*) AS calls,
                 count(*) FILTER (WHERE NOT success) AS failed_calls
               FROM model_usage WHERE organization_id = $1 AND created_at >= $2 GROUP BY 1, 2 ORDER BY cost DESC""",
            org, since)
        per_agent = await self.pool.fetch(
            """SELECT a.slug, a.name, COALESCE(sum(u.estimated_cost_usd), 0) AS cost, count(u.id) AS calls
               FROM agents a LEFT JOIN model_usage u ON u.agent_id = a.id AND u.created_at >= $2
               WHERE a.organization_id = $1 GROUP BY a.code, a.slug, a.name ORDER BY cost DESC, a.code""", org, since)
        return {"per_day": _rows(per_day), "per_model": _rows(per_model), "per_agent": _rows(per_agent)}

    # ---------------------------------------------------------------- settings
    async def members(self, org: UUID) -> list[dict]:
        return _rows(await self.pool.fetch(
            """SELECT u.id, au.email, u.display_name, m.role::text AS role, u.telegram_user_id, m.created_at
               FROM organization_members m JOIN users u ON u.id = m.user_id LEFT JOIN auth.users au ON au.id = u.id
               WHERE m.organization_id = $1 ORDER BY m.created_at""", org))

    async def organization(self, org: UUID) -> dict:
        return _row(await self.pool.fetchrow("SELECT id, slug, name, timezone, created_at FROM organizations WHERE id=$1", org))

    async def audit(self, org: UUID, limit: int = 100) -> list[dict]:
        return _rows(await self.pool.fetch(
            """SELECT created_at, actor_type::text AS actor_type, action, result, target_type, target_id, detail
               FROM audit_logs WHERE organization_id = $1 ORDER BY created_at DESC LIMIT $2""", org, limit))

    async def alerts(self, org: UUID, limit: int = 50) -> dict:
        cols = "id, key, severity, message, detail, occurrences, first_seen_at, last_seen_at, notified_at, resolved_at"
        return {
            "open": _rows(await self.pool.fetch(
                f"""SELECT {cols} FROM alerts WHERE organization_id = $1 AND resolved_at IS NULL
                    ORDER BY (severity = 'critical') DESC, last_seen_at DESC""", org)),
            "recent": _rows(await self.pool.fetch(
                f"""SELECT {cols} FROM alerts WHERE organization_id = $1 AND resolved_at IS NOT NULL
                    ORDER BY resolved_at DESC LIMIT $2""", org, limit)),
        }

    async def recent_events(self, org: UUID, since: datetime, limit: int = 200) -> list[dict[str, Any]]:
        return _rows(await self.pool.fetch(
            """SELECT 'task' AS kind, e.task_id AS id, e.event_type AS event, e.to_status::text AS status, e.created_at AS at
               FROM task_events e WHERE e.organization_id = $1 AND e.created_at > $2
               UNION ALL
               SELECT 'approval', ap.id, CASE WHEN ap.decided_at IS NOT NULL AND ap.decided_at > $2 THEN 'decided' ELSE 'requested' END,
                 ap.status::text, GREATEST(ap.created_at, COALESCE(ap.decided_at, ap.created_at))
               FROM approvals ap WHERE ap.organization_id = $1 AND (ap.created_at > $2 OR ap.decided_at > $2)
               UNION ALL
               SELECT 'agent', a.id, 'updated', a.status::text, a.updated_at FROM agents a
               WHERE a.organization_id = $1 AND a.updated_at > $2
               ORDER BY at LIMIT $3""", org, since, limit))
