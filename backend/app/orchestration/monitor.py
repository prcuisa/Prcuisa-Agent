"""Operational monitoring (brief section 13): evaluates conditions, keeps one open alert per condition in
``alerts``, tells the CEO through the coordinator bot when an alert opens, escalates, repeats after the renotify
interval, or resolves.

Conditions (thresholds in Settings, ``ALERT_*``):

* model errors            failed model calls in the last 15 min
* telegram delivery       failed Bot API sends in the last 15 min (counted in Redis by the gateway)
* failed jobs             tasks that FAILED in the last hour; enabled schedules whose last run errored
* queue backlog           oldest QUEUED task age; Redis stream lag + pending
* cost thresholds         org spend today / this month vs budget; agents at their daily budget
* runtime availability    open model circuits
* worker crash            a worker that restarts without a clean stop (``event.*`` alerts, auto-resolve after 1 h)

Every check reads real data. A failing check is logged and skipped; it never stops the worker.
"""
from __future__ import annotations

import json
import socket
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from app.core.logging import get_logger
from app.models.budget import period_starts

log = get_logger("monitor")

TG_FAILURES_KEY = "prcuisa:mon:telegram_send_failed"
WORKER_KEY_PREFIX = "prcuisa:worker:"
EVENT_TTL = timedelta(hours=1)


@dataclass(frozen=True)
class Finding:
    key: str
    severity: str            # warning | critical
    message: str
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Thresholds:
    model_errors_15m: int = 5
    telegram_failures_15m: int = 3
    failed_tasks_1h: int = 3
    queue_age_minutes: float = 10.0
    queue_backlog: int = 100
    cost_warn_pct: float = 80.0
    org_daily_usd: Decimal = Decimal("20")
    org_monthly_usd: Decimal = Decimal("400")
    renotify: timedelta = timedelta(hours=6)
    timezone: str = "Asia/Jakarta"

    @classmethod
    def from_settings(cls, s) -> Thresholds:
        return cls(model_errors_15m=s.alert_model_errors_15m, telegram_failures_15m=s.alert_telegram_failures_15m,
                   failed_tasks_1h=s.alert_failed_tasks_1h, queue_age_minutes=s.alert_queue_age_minutes,
                   queue_backlog=s.alert_queue_backlog, cost_warn_pct=s.alert_cost_warn_pct,
                   org_daily_usd=Decimal(str(s.org_daily_budget_usd)),
                   org_monthly_usd=Decimal(str(s.org_monthly_budget_usd)),
                   renotify=timedelta(hours=s.alert_renotify_hours), timezone=s.timezone)


async def record_telegram_failure(redis, slug: str) -> None:
    """Called by the Telegram gateway when a send fails. Keeps one hour of failure timestamps."""
    now = time.time()
    await redis.zadd(TG_FAILURES_KEY, {f"{now:.6f}:{slug}": now})
    await redis.zremrangebyscore(TG_FAILURES_KEY, 0, now - 3600)
    await redis.expire(TG_FAILURES_KEY, 7200)


class Monitor:
    def __init__(self, pool, organization_id: UUID, *, thresholds: Thresholds, redis=None, queue=None,
                 notifier=None, breaker=None):
        self.pool, self.org, self.t = pool, organization_id, thresholds
        self.redis, self.queue, self.notifier, self.breaker = redis, queue, notifier, breaker

    # ------------------------------------------------------------------ checks
    async def _model_errors(self, now: datetime) -> list[Finding]:
        r = await self.pool.fetchrow(
            """SELECT count(*) AS n, string_agg(DISTINCT model_id, ', ') AS models FROM model_usage
               WHERE organization_id = $1 AND NOT success AND created_at >= $2""", self.org, now - timedelta(minutes=15))
        n = r["n"]
        if n < self.t.model_errors_15m:
            return []
        sev = "critical" if n >= 3 * self.t.model_errors_15m else "warning"
        return [Finding("model.errors", sev, f"{n} failed model calls in the last 15 minutes ({r['models']}).",
                        {"count": n})]

    async def _telegram(self, now: datetime) -> list[Finding]:
        if self.redis is None:
            return []
        n = await self.redis.zcount(TG_FAILURES_KEY, now.timestamp() - 900, "+inf")
        if n < self.t.telegram_failures_15m:
            return []
        return [Finding("telegram.delivery", "warning", f"{n} Telegram messages failed to send in the last 15 minutes.",
                        {"count": n})]

    async def _failed_jobs(self, now: datetime) -> list[Finding]:
        out: list[Finding] = []
        n = await self.pool.fetchval(
            """SELECT count(*) FROM tasks WHERE organization_id = $1 AND status = 'FAILED' AND updated_at >= $2""",
            self.org, now - timedelta(hours=1))
        if n >= self.t.failed_tasks_1h:
            out.append(Finding("tasks.failed", "warning", f"{n} tasks failed in the last hour.", {"count": n}))
        bad = await self.pool.fetch(
            "SELECT name FROM scheduled_jobs WHERE organization_id = $1 AND enabled AND last_error IS NOT NULL ORDER BY name",
            self.org)
        if bad:
            names = [r["name"] for r in bad]
            out.append(Finding("schedules.errors", "warning", f"Scheduled jobs with errors: {', '.join(names)}.",
                               {"jobs": names}))
        return out

    async def _queue(self, now: datetime) -> list[Finding]:
        out: list[Finding] = []
        oldest = await self.pool.fetchval(
            "SELECT min(created_at) FROM tasks WHERE organization_id = $1 AND status = 'QUEUED'", self.org)
        if oldest is not None:
            age = (now - oldest).total_seconds() / 60
            if age >= self.t.queue_age_minutes:
                out.append(Finding("queue.stalled", "critical" if age >= 3 * self.t.queue_age_minutes else "warning",
                                   f"A task has been waiting in the queue for {age:.0f} minutes. Is the worker running?",
                                   {"oldest_minutes": round(age, 1)}))
        if self.queue is not None:
            backlog = 0
            for stream in (self.queue.tasks_stream, self.queue.telegram_stream):
                try:
                    for g in await self.queue.redis.xinfo_groups(stream):
                        backlog += int(g.get("lag") or 0) + int(g.get("pending") or 0)
                except Exception:       # stream not created yet
                    continue
            if backlog >= self.t.queue_backlog:
                out.append(Finding("queue.backlog", "warning", f"{backlog} queue messages are waiting or unacknowledged.",
                                   {"messages": backlog}))
        return out

    async def _costs(self, now: datetime) -> list[Finding]:
        out: list[Finding] = []
        day, month = period_starts(self.t.timezone, now)
        r = await self.pool.fetchrow(
            """SELECT coalesce(sum(estimated_cost_usd) FILTER (WHERE created_at >= $2), 0) AS day,
                      coalesce(sum(estimated_cost_usd), 0) AS month
               FROM model_usage WHERE organization_id = $1 AND created_at >= $3""", self.org, day, month)
        for scope, spent, limit in (("daily", r["day"], self.t.org_daily_usd), ("monthly", r["month"], self.t.org_monthly_usd)):
            if limit <= 0:
                continue
            pct = float(spent / limit * 100)
            if pct >= self.t.cost_warn_pct:
                sev = "critical" if pct >= 100 else "warning"
                out.append(Finding(f"cost.org_{scope}", sev,
                                   f"Organization {scope} spend is ${spent:.2f} of ${limit:.2f} ({pct:.0f}%)."
                                   + (" New model calls are refused until the period resets." if pct >= 100 else ""),
                                   {"spent_usd": str(spent), "limit_usd": str(limit), "pct": round(pct, 1)}))
        rows = await self.pool.fetch(
            """SELECT a.slug, a.daily_budget_usd AS budget, coalesce(sum(u.estimated_cost_usd), 0) AS spent
               FROM agents a LEFT JOIN model_usage u ON u.agent_id = a.id AND u.created_at >= $2
               WHERE a.organization_id = $1 GROUP BY a.slug, a.daily_budget_usd
               HAVING a.daily_budget_usd > 0 AND coalesce(sum(u.estimated_cost_usd), 0) >= a.daily_budget_usd""",
            self.org, day)
        for row in rows:
            out.append(Finding(f"cost.agent_daily:{row['slug']}", "warning",
                               f"{row['slug']} reached its daily budget (${row['spent']:.2f} of ${row['budget']:.2f}).",
                               {"agent": row["slug"], "spent_usd": str(row["spent"])}))
        return out

    async def _runtime(self, now: datetime) -> list[Finding]:
        if self.breaker is None:
            return []
        open_ = sorted(m for m, st in self.breaker.state().items() if st == "open")
        if not open_:
            return []
        return [Finding("runtime.circuit_open", "critical",
                        f"Model provider unavailable: circuit open for {', '.join(open_)}.", {"models": open_})]

    async def evaluate(self, now: datetime | None = None) -> list[Finding]:
        now = now or datetime.now(UTC)
        found: list[Finding] = []
        for check in (self._model_errors, self._telegram, self._failed_jobs, self._queue, self._costs, self._runtime):
            try:
                found.extend(await check(now))
            except Exception as exc:
                log.error("monitor_check_failed", check=check.__name__, error=f"{type(exc).__name__}: {str(exc)[:200]}")
        return found

    # ------------------------------------------------------------------ alert lifecycle
    async def tick(self, now: datetime | None = None) -> dict[str, int]:
        now = now or datetime.now(UTC)
        findings = {f.key: f for f in await self.evaluate(now)}
        stats = {"open": 0, "opened": 0, "resolved": 0, "notified": 0}
        open_rows = {r["key"]: r for r in await self.pool.fetch(
            "SELECT id, key, severity, notified_at, last_seen_at FROM alerts WHERE organization_id = $1 AND resolved_at IS NULL",
            self.org)}
        for key, f in findings.items():
            stats["notified"] += await self._raise(f, open_rows.get(key), now, stats)
        for key, row in open_rows.items():
            if key in findings:
                continue
            if key.startswith("event.") and now - row["last_seen_at"] < EVENT_TTL:
                stats["open"] += 1
                continue
            await self.pool.execute("UPDATE alerts SET resolved_at = $2 WHERE id = $1", row["id"], now)
            stats["resolved"] += 1
            stats["notified"] += await self._notify(f"✅ Resolved: {key}")
        return stats

    async def event(self, f: Finding, now: datetime | None = None) -> None:
        """One-off occurrence (e.g. a worker restart). Stays open for an hour, then resolves on its own."""
        assert f.key.startswith("event.")
        now = now or datetime.now(UTC)
        row = await self.pool.fetchrow(
            "SELECT id, key, severity, notified_at, last_seen_at FROM alerts WHERE organization_id=$1 AND key=$2 AND resolved_at IS NULL",
            self.org, f.key)
        await self._raise(f, row, now, {"open": 0, "opened": 0})

    async def _raise(self, f: Finding, row, now: datetime, stats: dict) -> int:
        stats["open"] += 1
        if row is None:
            alert_id = await self.pool.fetchval(
                """INSERT INTO alerts (organization_id, key, severity, message, detail, first_seen_at, last_seen_at)
                   VALUES ($1, $2, $3, $4, $5::jsonb, $6, $6)
                   ON CONFLICT (organization_id, key) WHERE resolved_at IS NULL
                   DO UPDATE SET last_seen_at = EXCLUDED.last_seen_at RETURNING id""",
                self.org, f.key, f.severity, f.message[:1000], json.dumps(f.detail, default=str), now)
            stats["opened"] += 1
            notify, prefix = True, "⚠️" if f.severity == "warning" else "🚨"
        else:
            alert_id = row["id"]
            escalated = row["severity"] == "warning" and f.severity == "critical"
            stale = row["notified_at"] is None or now - row["notified_at"] >= self.t.renotify
            await self.pool.execute(
                """UPDATE alerts SET severity = $2, message = $3, detail = $4::jsonb, last_seen_at = $5,
                   occurrences = occurrences + 1 WHERE id = $1""",
                alert_id, f.severity, f.message[:1000], json.dumps(f.detail, default=str), now)
            notify, prefix = escalated or stale, "🚨" if f.severity == "critical" else "⚠️"
        if not notify:
            return 0
        sent = await self._notify(f"{prefix} {f.severity.upper()} — {f.key}\n{f.message}")
        if sent:
            await self.pool.execute("UPDATE alerts SET notified_at = $2 WHERE id = $1", alert_id, now)
        return sent

    async def _notify(self, text: str) -> int:
        if self.notifier is None:
            return 0
        try:
            await self.notifier.ceo(text)
            return 1
        except Exception as exc:
            log.error("alert_notify_failed", error=f"{type(exc).__name__}: {str(exc)[:200]}")
            return 0


# ---------------------------------------------------------------------- worker liveness
def worker_key(host: str | None = None) -> str:
    return WORKER_KEY_PREFIX + (host or socket.gethostname())


async def worker_started(redis, host: str | None = None) -> bool:
    """Marks this worker host running. Returns True when the previous run on this host did not stop cleanly."""
    key = worker_key(host)
    prev = await redis.hget(key, "state")
    await redis.hset(key, mapping={"state": "running", "started": int(time.time()), "seen": int(time.time())})
    return prev == "running" or prev == b"running"


async def worker_heartbeat(redis, host: str | None = None) -> None:
    await redis.hset(worker_key(host), "seen", int(time.time()))


async def worker_stopped(redis, host: str | None = None) -> None:
    await redis.hset(worker_key(host), mapping={"state": "stopped", "seen": int(time.time())})


async def workers_alive(redis, max_age_s: float) -> tuple[int, int]:
    """(alive, known) worker hosts, alive = running with a heartbeat younger than max_age_s."""
    alive = known = 0
    now = time.time()
    async for key in redis.scan_iter(match=WORKER_KEY_PREFIX + "*", count=100):
        h = await redis.hgetall(key)
        h = {(k.decode() if isinstance(k, bytes) else k): (v.decode() if isinstance(v, bytes) else v) for k, v in h.items()}
        known += 1
        if h.get("state") == "running" and now - float(h.get("seen", 0)) <= max_age_s:
            alive += 1
    return alive, known
