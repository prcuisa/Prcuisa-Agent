"""Phase 4 through Telegram: webhook -> Redis stream -> worker -> task engine -> replies via the fake Bot API."""
import asyncio
import time
import uuid

import asyncpg
import httpx
import pytest
from fastapi import FastAPI
from redis.asyncio import Redis

from app.agents.definitions import load_definitions
from app.api import telegram as telegram_api
from app.config import REPO_ROOT, Settings
from app.core.container import build_services
from app.models.providers.scripted import ScriptedProvider
from app.orchestration.bootstrap import bootstrap
from app.orchestration.queue import WorkQueue
from tests.fake_telegram import FakeTelegram, fake_token
from tests.test_orchestration import Script, done, plan, sub

DEFS = load_definitions(REPO_ROOT / "agents")
CEO, FRIEND = 111111, 222222
SECRET = "a" * 40
TOKEN = fake_token(1, "arthur")
REDIS_URL = "redis://localhost:6390/0"


def upd(update_id, text, user=CEO):
    return {"update_id": update_id, "message": {"message_id": update_id + 500, "date": 1765000000,
            "chat": {"id": user, "type": "private"}, "from": {"id": user, "is_bot": False, "first_name": "T"},
            "text": text}}


@pytest.fixture
async def stack(migrated_db, tmp_path, monkeypatch):
    redis = Redis.from_url(REDIS_URL, decode_responses=True)
    try:
        await redis.ping()
    except Exception as exc:
        pytest.skip(f"test Redis not reachable: {exc}")
    pool = await asyncpg.create_pool(migrated_db, min_size=2, max_size=10)
    fake = FakeTelegram()
    for k, v in {"HERMES_HOME_ROOT": str(tmp_path / "h"), "TELEGRAM_API_BASE_URL": fake.url,
                 "TELEGRAM_CEO_USER_ID": str(CEO), "TELEGRAM_ALLOWED_USER_IDS": str(FRIEND),
                 "TASK_RETRY_BASE_S": "0", "TELEGRAM_RATE_LIMIT_BURST": "50",
                 "TELEGRAM_RATE_LIMIT_PER_MINUTE": "600"}.items():
        monkeypatch.setenv(k, v)
    script = Script()
    settings = Settings()
    services = build_services(settings, pool, DEFS, provider=ScriptedProvider(script))
    queue = WorkQueue(redis, prefix=f"t{uuid.uuid4().hex[:8]}:")
    rt = await bootstrap(settings, pool, redis, DEFS, services, queue=queue,
                         environ={"TELEGRAM_BOT_TOKEN_ARTHUR": TOKEN, "TELEGRAM_WEBHOOK_SECRET_ARTHUR": SECRET})
    worker = rt.worker(settings)
    worker._sweep_interval = 0.1
    stop = asyncio.Event()
    wtask = asyncio.create_task(worker.run(stop))
    app = FastAPI()
    app.include_router(telegram_api.router)
    app.state.telegram = rt.telegram
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://api.test")

    async def post(update):
        r = await http.post("/telegram/webhook/arthur", json=update,
                            headers={"x-telegram-bot-api-secret-token": SECRET})
        assert r.status_code == 200
        return r

    async def wait_sent(n, timeout=15):
        end = time.time() + timeout
        while time.time() < end:
            if len(fake.sent()) >= n:
                return [m["text"] for m in fake.sent()]
            await asyncio.sleep(0.05)
        raise AssertionError(f"expected {n} messages, got {[m['text'] for m in fake.sent()]}")

    yield {"post": post, "wait_sent": wait_sent, "script": script, "fake": fake, "pool": pool, "engine": rt.engine}
    stop.set()
    await asyncio.wait_for(wtask, 30)
    await rt.telegram.aclose()
    for key in (queue.tasks_stream, queue.telegram_stream):
        await redis.delete(key)
    fake.close()
    await pool.close()
    await redis.aclose()


async def test_ceo_request_is_delegated_and_reported_back(stack):
    s = stack["script"]
    s.planner = lambda m: plan(reply="Athena will research it.", subtasks=[sub("r", "athena", "Research")])
    s.workers["athena"] = lambda m: done("3 competitors found")
    s.consolidator = lambda m: done("Summary: market is crowded but viable.")
    await stack["post"](upd(1, "Research the AI receptionist market"))
    texts = await stack["wait_sent"](2)
    assert texts[0].startswith("Athena will research it.") and "Athena (Research)" in texts[0]
    assert texts[1] == "Summary: market is crowded but viable."
    sent = stack["fake"].sent()
    assert all(m["chat_id"] == CEO for m in sent) and sent[0]["reply_parameters"]["message_id"] == 501
    # the conversation with Arthur records the human-facing exchange, not JSON
    rows = await stack["pool"].fetch(
        """SELECT m.role::text, m.content FROM agent_messages m JOIN agents a ON a.id = m.agent_id
           WHERE a.slug = 'arthur' ORDER BY m.created_at""")
    assert [r["role"] for r in rows] == ["user", "assistant", "assistant"]
    assert rows[0]["content"] == "Research the AI receptionist market" and "{" not in rows[2]["content"][:1]
    # a later message carries that history into planning
    s.planner = lambda m: plan("answer", "Yes, as summarised.")
    await stack["post"](upd(2, "So should we build it?"))
    await stack["wait_sent"](3)
    last_call_msgs = [m for a, st, m in s.log if st == "plan"]
    assert len(last_call_msgs) == 2


async def test_redelivered_update_creates_one_task(stack):
    stack["script"].planner = lambda m: plan("answer", "hello")
    await stack["post"](upd(5, "hi"))
    await stack["post"](upd(5, "hi"))
    await stack["wait_sent"](1)
    await asyncio.sleep(0.5)
    assert len(stack["fake"].sent()) == 1
    assert await stack["pool"].fetchval("SELECT count(*) FROM tasks") == 1


async def test_tasks_cancel_and_approvals_commands(stack):
    s, eng = stack["script"], stack["engine"]
    s.planner = lambda m: plan(reply="Echo drafts the post.", subtasks=[sub("p", "echo", "Launch post")])
    s.workers["echo"] = lambda m: done("draft", approval_requests=[
        {"action_type": "content.publish", "summary": "Publish the launch post", "details": "...",
         "risk_level": "medium", "estimated_cost_usd": None}])
    s.consolidator = lambda m: done("Post drafted; publishing awaits your approval.")
    await stack["post"](upd(10, "Prepare the launch post"))
    texts = await stack["wait_sent"](3)              # ack, approval request to CEO, final report
    approval_msg = next(t for t in texts if t.startswith("Approval needed"))
    short = approval_msg.split("/approve ")[1].split()[0]

    await stack["post"](upd(11, "/approvals"))
    assert short in (await stack["wait_sent"](4))[-1]
    await stack["post"](upd(12, f"/approve {short}", user=FRIEND))
    assert (await stack["wait_sent"](5))[-1] == "Only the CEO can do that."
    await stack["post"](upd(13, f"/approve {short}"))
    out = (await stack["wait_sent"](6))[-1]
    assert out.startswith(f"Approved {short}") and "nothing was performed" in out
    await stack["post"](upd(14, f"/approve {short}"))
    assert "no longer pending" in (await stack["wait_sent"](7))[-1]

    await stack["post"](upd(15, "/tasks"))
    assert "COMPLETED" in (await stack["wait_sent"](8))[-1]

    # cancel a running request
    s.planner = lambda m: plan(reply="Nova scopes it.", subtasks=[sub("a", "nova", "Scope", deps=[]),
                                                                  sub("b", "atlas", "Build", deps=["a"])])
    s.workers["nova"] = lambda m: done("scoped")
    await stack["post"](upd(16, "Build the thing"))
    await stack["wait_sent"](9)
    root = (await eng.repo.recent_roots(eng.organization_id, 1))[0]
    before = len(stack["fake"].sent())
    await stack["post"](upd(17, f"/cancel {root.short_id}"))
    # Late deliveries from the earlier approval flow may still arrive: look for the /cancel answer itself.
    reply = ""
    for _ in range(300):
        new = [m["text"] for m in stack["fake"].sent()[before:]]
        hits = [t for t in new if t.startswith("Cancelled") or t == "That task has already finished."]
        if hits:
            reply = hits[0]
            break
        await asyncio.sleep(0.05)
    status = (await eng.repo.get(root.id)).status
    assert (reply.startswith("Cancelled") and status == "CANCELLED") or (
        reply == "That task has already finished." and status == "COMPLETED")
    audit = await stack["pool"].fetch("SELECT action, result FROM audit_logs WHERE action LIKE 'approval.%' ORDER BY created_at")
    assert ("approval.approve", "success") in [(a["action"], a["result"]) for a in audit]


async def test_coordinator_command_usage_and_unknown_ids(stack):
    await stack["post"](upd(30, "/task zzzz"))
    assert (await stack["wait_sent"](1))[-1] == "No task with that id."
    await stack["post"](upd(31, "/reject"))
    assert (await stack["wait_sent"](2))[-1] == "Usage: /reject <id> <reason>"
