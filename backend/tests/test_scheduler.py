"""Phase 6 scheduler: cron parsing, firing once per due time across concurrent workers, no catch-up storm,
invalid schedules disabled, and the dashboard endpoint to manage schedules."""
import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from app.orchestration.cron import Cron, CronError
from app.orchestration.scheduler import HEARTBEAT_KEY, Scheduler
from tests.test_dashboard_api import CEO, VIEWER, api, h, token  # noqa: F401
from tests.test_orchestration import orch  # noqa: F401

JKT = "Asia/Jakarta"


def utc(*a):
    return datetime(*a, tzinfo=UTC)


# ---------------------------------------------------------------- cron
@pytest.mark.parametrize("expr,after,expected", [
    ("0 7 * * *", utc(2026, 12, 5, 0, 30), utc(2026, 12, 6, 0, 0)),      # 07:00 WIB = 00:00 UTC, next day
    ("0 7 * * *", utc(2026, 12, 4, 23, 59), utc(2026, 12, 5, 0, 0)),
    ("*/15 * * * *", utc(2026, 12, 5, 1, 7), utc(2026, 12, 5, 1, 15)),
    ("30 17 * * 1-5", utc(2026, 12, 5, 0, 0), utc(2026, 12, 7, 10, 30)),   # Sat -> Mon 17:30 WIB
    ("0 9 1 * *", utc(2026, 12, 5, 0, 0), utc(2027, 1, 1, 2, 0)),
    ("0 0 29 2 *", utc(2026, 3, 1), utc(2028, 2, 28, 17, 0)),              # next Feb 29 (leap year)
    ("0 8 13 * 5", utc(2026, 12, 5), utc(2026, 12, 11, 1, 0)),             # dom OR dow: Friday 11th first
    ("0 0 * * 7", utc(2026, 12, 5), utc(2026, 12, 5, 17, 0)),              # 7 = Sunday (00:00 WIB Sun)
])
def test_next_run(expr, after, expected):
    assert Cron.parse(expr).next_after(after, JKT) == expected


def test_dst_gap_is_skipped():
    # 02:30 does not exist on 2027-03-14 in New York; the next real 02:30 is the following day
    nxt = Cron.parse("30 2 * * *").next_after(datetime(2027, 3, 14, 5, 0, tzinfo=UTC), "America/New_York")
    assert nxt == datetime(2027, 3, 15, 6, 30, tzinfo=UTC)


@pytest.mark.parametrize("expr", ["", "* * * *", "60 * * * *", "* 24 * * *", "* * 0 * *", "* * * 13 *",
                                  "*/0 * * * *", "5-1 * * * *", "a * * * *", "1,,2 * * * *", "* * * * 8"])
def test_invalid(expr):
    with pytest.raises(CronError):
        Cron.parse(expr)


# ---------------------------------------------------------------- scheduler against the real engine
async def test_due_job_fires_once_even_with_concurrent_workers(orch):  # noqa: F811
    e, pool, redis = orch["engine"], orch["pool"], orch["redis"]
    job = await pool.fetchrow("SELECT id, name FROM scheduled_jobs WHERE name='arthur_morning_briefing'")
    now = datetime.now(UTC)
    await pool.execute("UPDATE scheduled_jobs SET enabled=true, next_run_at=$2 WHERE id=$1", job["id"], now - timedelta(minutes=1))
    a, b = Scheduler(pool, e, redis=redis), Scheduler(pool, e, redis=redis)
    stats = await asyncio.gather(a.tick(now), b.tick(now), a.tick(now))
    assert sum(s["fired"] for s in stats) == 1
    tasks = await pool.fetch("SELECT id, title, origin->>'channel' AS ch FROM tasks WHERE origin->>'schedule_id' = $1",
                             str(job["id"]))
    assert len(tasks) == 1 and tasks[0]["ch"] == "schedule" and tasks[0]["title"].startswith("[schedule]")
    row = await pool.fetchrow("SELECT next_run_at, run_count, last_task_id FROM scheduled_jobs WHERE id=$1", job["id"])
    assert row["run_count"] == 1 and row["last_task_id"] == tasks[0]["id"] and row["next_run_at"] > now
    assert await redis.exists(HEARTBEAT_KEY)
    await redis.delete(HEARTBEAT_KEY)
    t = await e.repo.get(tasks[0]["id"])
    assert t.agent_slug == "arthur"
    job_cap = await pool.fetchval("SELECT max_cost_usd FROM scheduled_jobs WHERE id=$1", job["id"])
    assert t.cost_limit_usd == min(job_cap, e.cfg.tree_cost_limit_usd)      # the job's cap bounds the tree


async def test_missed_runs_fire_once_then_resume_from_now(orch):  # noqa: F811
    e, pool = orch["engine"], orch["pool"]
    job = await pool.fetchval("SELECT id FROM scheduled_jobs WHERE name='arthur_morning_briefing'")
    now = datetime.now(UTC)
    await pool.execute("UPDATE scheduled_jobs SET enabled=true, next_run_at=$2 WHERE id=$1", job, now - timedelta(days=10))
    s = Scheduler(pool, e)
    assert (await s.tick(now))["fired"] == 1
    assert (await s.tick(now))["fired"] == 0                    # not ten catch-up runs
    nxt = await pool.fetchval("SELECT next_run_at FROM scheduled_jobs WHERE id=$1", job)
    assert now < nxt <= now + timedelta(days=1)


async def test_newly_enabled_job_waits_for_its_next_time_and_disabled_jobs_never_fire(orch):  # noqa: F811
    e, pool = orch["engine"], orch["pool"]
    s = Scheduler(pool, e)
    assert (await s.tick())["fired"] == 0                       # all seeded jobs are disabled
    job = await pool.fetchval("SELECT id FROM scheduled_jobs WHERE name='arthur_morning_briefing'")
    await pool.execute("UPDATE scheduled_jobs SET enabled=true WHERE id=$1", job)
    st = await s.tick()
    assert st == {"fired": 0, "initialised": 1, "invalid": 0}
    assert await pool.fetchval("SELECT next_run_at FROM scheduled_jobs WHERE id=$1", job) > datetime.now(UTC)
    assert await pool.fetchval("SELECT count(*) FROM tasks") == 0


async def test_invalid_schedule_is_disabled_with_a_reason(orch):  # noqa: F811
    e, pool = orch["engine"], orch["pool"]
    job = await pool.fetchval("SELECT id FROM scheduled_jobs WHERE name='arthur_morning_briefing'")
    await pool.execute("UPDATE scheduled_jobs SET enabled=true, cron_expression='99 * * * *' WHERE id=$1", job)
    assert (await Scheduler(pool, e).tick())["invalid"] == 1
    row = await pool.fetchrow("SELECT enabled, last_error FROM scheduled_jobs WHERE id=$1", job)
    assert row["enabled"] is False and "invalid schedule" in row["last_error"]


# ---------------------------------------------------------------- dashboard endpoint
async def test_schedule_patch_is_validated_role_checked_and_audited(api):
    c, pool = api["c"], api["pool"]
    job = await pool.fetchval("SELECT id FROM scheduled_jobs WHERE name='nova_daily_digest'") or \
        await pool.fetchval("SELECT id FROM scheduled_jobs LIMIT 1")
    url = f"/api/v1/schedules/{job}"
    assert c.patch(url, json={"enabled": True}, headers=h(token(VIEWER))).status_code == 403
    assert c.patch(url, json={"cron_expression": "99 * * * *"}, headers=h(token(CEO))).status_code == 422
    assert c.patch(url, json={"cron_expression": "rm -rf /"}, headers=h(token(CEO))).status_code == 422
    r = c.patch(url, json={"enabled": True, "cron_expression": "0 8 * * 1-5"}, headers=h(token(CEO)))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["enabled"] is True and body["cron_expression"] == "0 8 * * 1-5" and body["next_run_preview"]
    assert await pool.fetchval("SELECT next_run_at FROM scheduled_jobs WHERE id=$1", job) is None   # scheduler sets it
    assert await pool.fetchval("SELECT count(*) FROM audit_logs WHERE action='schedule.update'") == 1
    wf = c.get("/api/v1/workflows", headers=h(token(VIEWER))).json()
    assert wf["scheduler_running"] is False
    assert any(s["id"] == str(job) and s["enabled"] for s in wf["schedules"])
