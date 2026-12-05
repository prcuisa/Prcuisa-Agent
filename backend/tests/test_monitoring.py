"""Phase 7 monitoring: conditions -> one open alert per key -> CEO notified on open/escalation/renotify/resolve."""
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

from app.orchestration.monitor import (
    TG_FAILURES_KEY, Finding, Monitor, Thresholds, record_telegram_failure, worker_heartbeat, worker_started,
    worker_stopped, workers_alive,
)
from app.telegram.notifier import TelegramNotifier
from tests.test_orchestration import FakeNotifier, orch  # noqa: F401


def mon(o, notifier=None, breaker=None, **t):
    th = Thresholds(**({"model_errors_15m": 3, "telegram_failures_15m": 2, "failed_tasks_1h": 2,
                        "queue_age_minutes": 5, "org_daily_usd": Decimal("10"), "org_monthly_usd": Decimal("100")} | t))
    return Monitor(o["pool"], o["engine"].organization_id, thresholds=th, redis=o["redis"], queue=o["queue"],
                   notifier=notifier if notifier is not None else FakeNotifier(), breaker=breaker)


async def agent_id(pool, slug):
    return await pool.fetchval("SELECT id FROM agents WHERE slug=$1", slug)


async def usage(pool, org, agent, *, cost="0", success=True, n=1, at=None):
    for _ in range(n):
        await pool.execute(
            """INSERT INTO model_usage (organization_id, agent_id, provider, model_id, tier, input_tokens, output_tokens,
                 estimated_cost_usd, success, created_at) VALUES ($1,$2,'anthropic','claude-sonnet-5-5','default',1,1,$3,$4,
                 coalesce($5, now()))""", org, agent, Decimal(cost), success, at)


async def test_quiet_system_raises_nothing(orch):  # noqa: F811
    await orch["redis"].delete(TG_FAILURES_KEY)
    m = mon(orch)
    assert await m.evaluate() == []
    assert (await m.tick())["opened"] == 0 and m.notifier.ceo_messages == []


async def test_alert_lifecycle_open_dedupe_renotify_escalate_resolve(orch):  # noqa: F811
    pool, org = orch["pool"], orch["engine"].organization_id
    m = mon(orch)
    nova = await agent_id(pool, "nova")
    await usage(pool, org, nova, success=False, n=3)
    now = datetime.now(UTC)

    st = await m.tick(now)
    assert st["opened"] == 1 and len(m.notifier.ceo_messages) == 1
    assert m.notifier.ceo_messages[0].startswith("⚠️ WARNING — model.errors") and "3 failed model calls" in m.notifier.ceo_messages[0]
    await m.tick(now + timedelta(minutes=1))                   # still open: no repeat message, one row
    assert len(m.notifier.ceo_messages) == 1
    rows = await pool.fetch("SELECT * FROM alerts WHERE key='model.errors'")
    assert len(rows) == 1 and rows[0]["occurrences"] == 2 and rows[0]["resolved_at"] is None

    await usage(pool, org, nova, success=False, n=6)           # 9 >= 3x threshold: escalates, notifies at once
    await m.tick(now + timedelta(minutes=2))
    assert m.notifier.ceo_messages[-1].startswith("🚨 CRITICAL — model.errors")

    await m.tick(now + timedelta(minutes=20))                  # the errors left the 15-minute window
    assert m.notifier.ceo_messages[-1] == "✅ Resolved: model.errors"
    assert await pool.fetchval("SELECT resolved_at IS NOT NULL FROM alerts WHERE key='model.errors'")

    await usage(pool, org, nova, success=False, n=3)           # recurs: a NEW alert row, notified again
    await m.tick(datetime.now(UTC))
    assert await pool.fetchval("SELECT count(*) FROM alerts WHERE key='model.errors'") == 2


async def test_renotify_after_interval_while_still_open(orch):  # noqa: F811
    pool, org = orch["pool"], orch["engine"].organization_id
    m = mon(orch, renotify=timedelta(minutes=30))
    await pool.execute("UPDATE agents SET daily_budget_usd = 50 WHERE slug = 'sage'")    # only the org alert
    await usage(pool, org, await agent_id(pool, "sage"), cost="8.5")        # 85% of the $10 daily budget
    now = datetime.now(UTC)
    await m.tick(now)
    await m.tick(now + timedelta(minutes=10))
    assert len(m.notifier.ceo_messages) == 1 and "cost.org_daily" in m.notifier.ceo_messages[0]
    await m.tick(now + timedelta(minutes=31))
    assert len(m.notifier.ceo_messages) == 2


async def test_cost_thresholds_org_and_agent(orch):  # noqa: F811
    pool, org = orch["pool"], orch["engine"].organization_id
    await pool.execute("UPDATE agents SET daily_budget_usd = 2 WHERE slug = 'ledger'")
    await usage(pool, org, await agent_id(pool, "ledger"), cost="10.50")
    keys = {f.key: f for f in await mon(orch).evaluate()}
    assert keys["cost.org_daily"].severity == "critical" and "refused" in keys["cost.org_daily"].message
    assert "cost.org_monthly" not in keys                              # $10.50 of $100 < 80%
    assert keys["cost.agent_daily:ledger"].detail["agent"] == "ledger"


async def test_failed_jobs_queue_stall_telegram_and_circuit(orch):  # noqa: F811
    pool, org, redis = orch["pool"], orch["engine"].organization_id, orch["redis"]
    arthur = await agent_id(pool, "arthur")
    for title, status, age in (("f1", "FAILED", 1), ("f2", "FAILED", 2), ("old", "FAILED", 120), ("q", "QUEUED", 20)):
        await pool.execute(
            """INSERT INTO tasks (organization_id, created_by_type, title, assigned_agent_id, status, created_at, updated_at)
               VALUES ($1, 'system', $2, $3, $4::task_status, now() - make_interval(mins => $5), now() - make_interval(mins => $5))""",
            org, title, arthur, status, age)
    await pool.execute("UPDATE scheduled_jobs SET enabled = true, last_error = 'boom' WHERE name = 'nova_daily_digest'")
    await redis.delete(TG_FAILURES_KEY)
    for _ in range(2):
        await record_telegram_failure(redis, "arthur")
    breaker = SimpleNamespace(state=lambda: {"claude-opus-5-5": "open", "claude-haiku-5-5": "closed"})
    keys = {f.key: f for f in await mon(orch, breaker=breaker).evaluate()}
    assert keys["tasks.failed"].detail["count"] == 2                   # the 2-hour-old failure is outside the window
    if await pool.fetchval("SELECT count(*) FROM scheduled_jobs WHERE name='nova_daily_digest'"):
        assert keys["schedules.errors"].detail["jobs"] == ["nova_daily_digest"]
    assert keys["queue.stalled"].detail["oldest_minutes"] >= 19
    assert keys["telegram.delivery"].detail["count"] == 2
    assert keys["runtime.circuit_open"].detail["models"] == ["claude-opus-5-5"]
    await redis.delete(TG_FAILURES_KEY)


async def test_worker_restart_detection_and_liveness(orch):  # noqa: F811
    redis = orch["redis"]
    host = f"test-{time.time_ns()}"
    assert await worker_started(redis, host) is False            # first start
    await worker_stopped(redis, host)
    assert await worker_started(redis, host) is False            # clean stop -> clean start
    assert await worker_started(redis, host) is True             # started again without a stop -> crash
    await worker_heartbeat(redis, host)
    alive, known = await workers_alive(redis, 60)
    assert alive >= 1 and known >= 1
    await redis.hset(f"prcuisa:worker:{host}", "seen", int(time.time()) - 600)
    alive2, _ = await workers_alive(redis, 60)
    assert alive2 == alive - 1
    await redis.delete(f"prcuisa:worker:{host}")

    m = mon(orch)
    now = datetime.now(UTC)
    await m.event(Finding("event.worker_restart", "warning", "A worker restarted without a clean stop."), now)
    assert "event.worker_restart" in m.notifier.ceo_messages[0]
    assert (await m.tick(now + timedelta(minutes=30)))["resolved"] == 0      # events stay open for an hour
    assert (await m.tick(now + timedelta(minutes=61)))["resolved"] == 1


async def test_notification_failure_is_retried_on_next_tick(orch):  # noqa: F811
    class Flaky(FakeNotifier):
        fail = True

        async def ceo(self, text):
            if self.fail:
                raise RuntimeError("telegram down")
            await super().ceo(text)

    pool, org = orch["pool"], orch["engine"].organization_id
    n = Flaky()
    m = mon(orch, notifier=n)
    await usage(pool, org, await agent_id(pool, "nova"), success=False, n=3)
    now = datetime.now(UTC)
    await m.tick(now)
    assert await pool.fetchval("SELECT notified_at FROM alerts WHERE key='model.errors'") is None
    n.fail = False
    await m.tick(now + timedelta(minutes=1))
    assert len(n.ceo_messages) == 1


async def test_scheduled_reports_reach_the_ceo_from_the_agents_bot():
    sent = []

    class GW:
        bots = {"arthur": object(), "athena": object()}

        async def send_text(self, slug, chat_id, text, reply_to=None):
            sent.append((slug, chat_id, text))

    n = TelegramNotifier(GW(), 4242)
    await n.task_reply(SimpleNamespace(origin={"channel": "schedule"}, agent_slug="athena"), "Daily intelligence")
    await n.task_reply(SimpleNamespace(origin={"channel": "schedule"}, agent_slug="ledger"), "Financial report")
    await n.task_reply(SimpleNamespace(origin={"channel": "dashboard"}, agent_slug="nova"), "not sent")
    assert sent == [("athena", 4242, "Daily intelligence"), ("arthur", 4242, "Financial report")]


async def test_worker_runs_the_monitor_and_reports_its_own_unclean_restart(orch):  # noqa: F811
    import asyncio
    import socket

    from app.orchestration.worker import Worker
    pool, org, q = orch["pool"], orch["engine"].organization_id, orch["queue"]
    key = f"prcuisa:worker:{q.prefix}{socket.gethostname()}-mon"
    m = mon(orch)
    w = Worker(q, monitor=m, monitor_interval_s=0.2, sweep_interval_s=0.05)
    w._host = q.prefix + socket.gethostname() + "-mon"
    await orch["redis"].hset(key, mapping={"state": "running", "seen": 0})     # previous run was killed
    await usage(pool, org, await agent_id(pool, "nova"), success=False, n=3)
    stop = asyncio.Event()
    task = asyncio.create_task(w.run(stop))
    for _ in range(100):
        if len(m.notifier.ceo_messages) >= 2:
            break
        await asyncio.sleep(0.05)
    stop.set()
    await asyncio.wait_for(task, 10)
    assert any("event.worker_restart" in t for t in m.notifier.ceo_messages)
    assert any("model.errors" in t for t in m.notifier.ceo_messages)
    assert await orch["redis"].hget(key, "state") == "stopped"            # clean stop recorded
    await orch["redis"].delete(key)
