"""DB-driven scheduler (ADR-010): turns due scheduled_jobs into tasks.

Runs inside every worker's maintenance loop. Several workers may tick at once; a job fires only for the worker
whose conditional UPDATE moves next_run_at forward (optimistic claim), and the task's dedupe key makes a
double fire impossible even then. Missed runs (downtime) fire once, then the schedule resumes from now: no
catch-up storm. Jobs are disabled by default; budgets and limits are enforced by the engine as for any task.
"""
from __future__ import annotations

import time
from datetime import UTC, datetime
from uuid import UUID

import asyncpg

from app.core.logging import get_logger
from app.orchestration.cron import Cron, CronError

log = get_logger("scheduler")
HEARTBEAT_KEY = "prcuisa:scheduler:heartbeat"


class Scheduler:
    def __init__(self, pool: asyncpg.Pool, engine, *, redis=None, heartbeat_ttl_s: int = 120):
        self.pool, self.engine, self.redis, self._ttl = pool, engine, redis, heartbeat_ttl_s

    async def tick(self, now: datetime | None = None) -> dict[str, int]:
        now = now or datetime.now(UTC)
        stats = {"fired": 0, "initialised": 0, "invalid": 0}
        rows = await self.pool.fetch(
            """SELECT j.id, j.name, j.cron_expression, j.timezone, j.prompt_template, j.next_run_at, j.max_cost_usd, a.slug
               FROM scheduled_jobs j JOIN agents a ON a.id = j.agent_id
               WHERE j.enabled AND j.organization_id = $1 AND (j.next_run_at IS NULL OR j.next_run_at <= $2)
               ORDER BY j.next_run_at NULLS FIRST LIMIT 50""", self.engine.organization_id, now)
        for r in rows:
            try:
                cron = Cron.parse(r["cron_expression"])
                nxt = cron.next_after(now, r["timezone"])
            except (CronError, ValueError, KeyError) as exc:
                stats["invalid"] += 1
                await self.pool.execute("UPDATE scheduled_jobs SET enabled = false, last_error = $2 WHERE id = $1",
                                        r["id"], f"disabled: invalid schedule ({exc})"[:2000])
                log.warning("schedule_invalid", job=r["name"], error=str(exc))
                continue
            if r["next_run_at"] is None:          # newly enabled: first run at the next matching time
                await self.pool.execute("UPDATE scheduled_jobs SET next_run_at = $2 WHERE id = $1 AND next_run_at IS NULL",
                                        r["id"], nxt)
                stats["initialised"] += 1
                continue
            claimed = await self.pool.fetchval(
                """UPDATE scheduled_jobs SET next_run_at = $3, last_run_at = $4, run_count = run_count + 1
                   WHERE id = $1 AND enabled AND next_run_at = $2 RETURNING id""", r["id"], r["next_run_at"], nxt, now)
            if claimed is None:
                continue                          # another worker took it
            await self._fire(r, now)
            stats["fired"] += 1
        if self.redis is not None:
            try:
                await self.redis.set(HEARTBEAT_KEY, str(int(time.time())), ex=self._ttl)
            except Exception as exc:  # heartbeat is informational only
                log.warning("scheduler_heartbeat_failed", error=str(exc)[:200])
        return stats

    async def _fire(self, r, now: datetime) -> None:
        due: datetime = r["next_run_at"]
        try:
            task_id, _ = await self.engine.submit(
                r["prompt_template"], agent_slug=r["slug"], title=f"[schedule] {r['name']}",
                origin={"channel": "schedule", "schedule_id": str(r["id"]), "due_at": due.isoformat()},
                dedupe_key=f"sched:{r['id']}:{due.isoformat()}", cost_limit_usd=r["max_cost_usd"])
            await self.pool.execute("UPDATE scheduled_jobs SET last_task_id = $2, last_error = NULL WHERE id = $1",
                                    r["id"], task_id)
            log.info("schedule_fired", job=r["name"], task_id=str(task_id))
        except Exception as exc:
            await self.pool.execute("UPDATE scheduled_jobs SET last_error = $2 WHERE id = $1",
                                    r["id"], f"{type(exc).__name__}: {str(exc)[:500]}")
            log.error("schedule_fire_failed", job=r["name"], error=str(exc)[:300])


async def scheduler_alive(redis) -> bool:
    if redis is None:
        return False
    try:
        return bool(await redis.exists(HEARTBEAT_KEY))
    except Exception:
        return False


def validate_cron(expr: str, tz: str) -> datetime:
    """Raises CronError for an invalid expression or timezone; returns the next run (UTC) otherwise."""
    try:
        return Cron.parse(expr).next_after(datetime.now(UTC), tz)
    except KeyError as exc:
        raise CronError(f"unknown timezone {tz!r}") from exc


__all__ = ["Scheduler", "scheduler_alive", "validate_cron", "HEARTBEAT_KEY", "UUID"]
