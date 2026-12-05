"""Phase 3 integration: webhook security, dedupe, allowlist, rate limit, commands and agent turns, against the
real migrated schema, Redis on :6390, a scripted model provider and a local fake Telegram API."""
import json
import time
import uuid

import asyncpg
import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from redis.asyncio import Redis

from app.agents.definitions import load_definitions
from app.api import telegram as telegram_api
from app.config import REPO_ROOT, Settings
from app.core.container import build_services
from app.models.providers.scripted import ScriptedProvider
from app.telegram.ratelimit import TokenBucketLimiter
from app.telegram.setup import build_gateway
from tests.fake_telegram import FakeTelegram, fake_token

DEFS = load_definitions(REPO_ROOT / "agents")
CEO, FRIEND, STRANGER = 111111, 222222, 999999
SECRETS = {"arthur": "a" * 40, "athena": "b" * 40}
TOKENS = {"arthur": fake_token(1, "arthur"), "athena": fake_token(2, "athena")}
REDIS_URL = "redis://localhost:6390/0"


def bot_env():
    env = {}
    for slug in SECRETS:
        env[f"TELEGRAM_BOT_TOKEN_{slug.upper()}"] = TOKENS[slug]
        env[f"TELEGRAM_WEBHOOK_SECRET_{slug.upper()}"] = SECRETS[slug]
    return env


def upd(update_id, text, user=CEO, chat=None, chat_type="private", is_bot=False):
    return {"update_id": update_id, "message": {
        "message_id": update_id + 500, "date": 1765000000, "chat": {"id": chat or user, "type": chat_type},
        "from": {"id": user, "is_bot": is_bot, "first_name": "T"}, "text": text}}


@pytest.fixture
async def tg(migrated_db, tmp_path, monkeypatch):
    redis = Redis.from_url(REDIS_URL, decode_responses=True)
    try:
        await redis.ping()
    except Exception as exc:
        pytest.skip(f"test Redis not reachable: {exc}")
    pool = await asyncpg.create_pool(migrated_db, min_size=1, max_size=6)
    fake = FakeTelegram()
    monkeypatch.setenv("HERMES_HOME_ROOT", str(tmp_path / "hermes"))
    monkeypatch.setenv("TELEGRAM_API_BASE_URL", fake.url)
    monkeypatch.setenv("TELEGRAM_CEO_USER_ID", str(CEO))
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", str(FRIEND))
    replies: list[str] = []
    provider = ScriptedProvider(lambda m, s, msgs: replies.pop(0) if replies else f"answer from {m}")
    settings = Settings()
    services = build_services(settings, pool, DEFS, provider=provider)

    async def make(services_=services, per_minute=600, burst=50):
        gw, statuses = await build_gateway(settings, pool, redis, DEFS, services_, environ=bot_env())
        gw._limiter = TokenBucketLimiter(redis, per_minute=per_minute, burst=burst, prefix=f"t:{uuid.uuid4().hex}")
        app = FastAPI()
        app.include_router(telegram_api.router)
        app.state.telegram = gw
        http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://api.test")

        async def post(slug, update, secret=None, raw=None, headers=None):
            h = {"content-type": "application/json",
                 "x-telegram-bot-api-secret-token": SECRETS.get(slug, "x") if secret is None else secret}
            h.update(headers or {})
            r = await http.post(f"/telegram/webhook/{slug}", content=raw if raw is not None else json.dumps(update),
                                headers=h)
            await gw.drain()
            return r
        return gw, post, http, statuses

    state = {"pool": pool, "fake": fake, "provider": provider, "replies": replies, "make": make,
             "org": await pool.fetchval("SELECT id FROM organizations WHERE slug='prcuisa'")}
    yield state
    fake.close()
    await pool.close()
    await redis.aclose()


def texts(fake, slug=None):
    return [m["text"] for m in fake.sent(TOKENS[slug] if slug else None)]


# ---------------------------------------------------------------- webhook security
async def test_only_configured_bots_have_a_webhook(tg):
    gw, post, _, statuses = await tg["make"]()
    assert sorted(gw.bots) == ["arthur", "athena"]
    assert (await post("nova", upd(1, "hi"))).status_code == 404          # agent exists, bot not configured
    assert (await post("nobody", upd(1, "hi"))).status_code == 404        # no such agent
    assert {s.slug: s.state for s in statuses}["nova"] == "missing_token"


async def test_secret_must_match_this_bot(tg):
    gw, post, _, _ = await tg["make"]()
    assert (await post("arthur", upd(1, "hi"), secret="")).status_code == 401
    assert (await post("arthur", upd(1, "hi"), secret="a" * 39)).status_code == 401
    # athena's valid secret is not valid for arthur's webhook
    assert (await post("arthur", upd(1, "hi"), secret=SECRETS["athena"])).status_code == 401
    assert tg["fake"].calls == [] and tg["provider"].calls == []
    assert await tg["pool"].fetchval("SELECT count(*) FROM telegram_updates") == 0


async def test_oversized_and_malformed_bodies(tg):
    gw, post, _, _ = await tg["make"]()
    big = json.dumps(upd(1, "x" * 10)) + " " * (gw.max_body_bytes + 1)
    assert (await post("arthur", None, raw=big)).status_code == 413
    r = await post("arthur", None, raw="{not json")
    assert r.status_code == 200 and r.json()["ignored"] == "invalid update"   # 200: stop Telegram redelivering
    assert tg["provider"].calls == []


# ---------------------------------------------------------------- happy path
async def test_ceo_message_gets_agent_reply_and_is_persisted(tg):
    gw, post, _, _ = await tg["make"]()
    tg["replies"].append("Arthur: here is the plan.")
    r = await post("arthur", upd(10, "What's the plan?"))
    assert r.status_code == 200 and r.json() == {"ok": True}
    sent = tg["fake"].sent(TOKENS["arthur"])
    assert [m["text"] for m in sent] == ["Arthur: here is the plan."]
    assert sent[0]["chat_id"] == CEO and sent[0]["reply_parameters"]["message_id"] == 510
    assert "parse_mode" not in sent[0]
    assert any(c["method"] == "sendChatAction" for c in tg["fake"].calls)
    pool = tg["pool"]
    assert await pool.fetchval("SELECT processed_at IS NOT NULL FROM telegram_updates WHERE update_id=10")
    rows = await pool.fetch("""SELECT m.role::text, m.content FROM agent_messages m JOIN agent_sessions s ON s.id=m.session_id
                               WHERE s.external_chat_id=$1 ORDER BY m.created_at""", str(CEO))
    assert [(x["role"], x["content"]) for x in rows] == [("user", "What's the plan?"), ("assistant", "Arthur: here is the plan.")]
    assert await pool.fetchval("SELECT request_id FROM agent_runs") == "tg-arthur-10"


async def test_duplicate_delivery_is_processed_once(tg):
    gw, post, _, _ = await tg["make"]()
    assert (await post("arthur", upd(20, "once"))).json() == {"ok": True}
    assert (await post("arthur", upd(20, "once"))).json() == {"ok": True, "duplicate": True}
    assert len(tg["provider"].calls) == 1 and len(tg["fake"].sent()) == 1
    # the same update_id on ANOTHER bot is a different update
    assert (await post("athena", upd(20, "once"))).json() == {"ok": True}


async def test_conversation_continues_and_reset_starts_fresh(tg):
    gw, post, _, _ = await tg["make"]()
    tg["replies"].extend(["A1", "A2", "A3"])
    await post("arthur", upd(30, "first"))
    await post("arthur", upd(31, "second"))
    assert [m.content for m in tg["provider"].calls[-1]["messages"]] == ["first", "A1", "second"]
    await post("arthur", upd(32, "/reset"))
    assert texts(tg["fake"])[-1] == "Started a new conversation."
    await post("arthur", upd(33, "third"))
    assert [m.content for m in tg["provider"].calls[-1]["messages"]] == ["third"]
    # history is archived, not deleted
    assert await tg["pool"].fetchval("SELECT count(*) FROM agent_messages") == 6


async def test_each_bot_has_its_own_session(tg):
    gw, post, _, _ = await tg["make"]()
    await post("arthur", upd(40, "secret plan for arthur"))
    await post("athena", upd(41, "research question"))
    athena_call = tg["provider"].calls[-1]
    assert [m.content for m in athena_call["messages"]] == ["research question"]
    assert "Athena" in str(athena_call["system"]) and "# Arthur" not in str(athena_call["system"])
    assert await tg["pool"].fetchval("SELECT count(DISTINCT agent_id) FROM agent_sessions") == 2


async def test_long_reply_is_split(tg):
    gw, post, _, _ = await tg["make"]()
    tg["replies"].append("\n\n".join("para %d " % i + "lorem " * 400 for i in range(5)))
    await post("arthur", upd(50, "long please"))
    sent = tg["fake"].sent()
    assert len(sent) >= 3 and all(len(m["text"]) <= 4096 for m in sent)
    assert "reply_parameters" in sent[0] and all("reply_parameters" not in m for m in sent[1:])


# ---------------------------------------------------------------- access control
async def test_strangers_groups_and_bots_are_ignored_silently(tg):
    gw, post, _, _ = await tg["make"]()
    await post("arthur", upd(60, "let me in", user=STRANGER))
    await post("arthur", upd(61, "group msg", chat=-100123, chat_type="supergroup"))
    await post("arthur", upd(62, "i am a bot", is_bot=True))
    await post("arthur", {"update_id": 63, "edited_message": {"x": 1}})
    assert tg["fake"].sent() == [] and tg["provider"].calls == []
    denied = await tg["pool"].fetch("SELECT action, result, detail->>'telegram_user_id' AS u FROM audit_logs")
    assert [(d["action"], d["result"], d["u"]) for d in denied] == [("telegram.message", "denied", str(STRANGER))]
    assert await tg["pool"].fetchval("SELECT count(*) FROM telegram_updates WHERE processed_at IS NOT NULL") == 4


async def test_pause_resume_are_ceo_only_and_audited(tg):
    gw, post, _, _ = await tg["make"]()
    await post("arthur", upd(70, "/pause", user=FRIEND))
    assert texts(tg["fake"])[-1] == "Only the CEO can do that."
    await post("arthur", upd(71, "/pause"))
    assert texts(tg["fake"])[-1].endswith("is now paused.")
    await post("arthur", upd(72, "are you there?", user=FRIEND))
    assert "paused" in texts(tg["fake"])[-1] and tg["provider"].calls == []
    await post("arthur", upd(73, "/resume"))
    await post("arthur", upd(74, "back?", user=FRIEND))
    assert len(tg["provider"].calls) == 1
    audit = await tg["pool"].fetch("SELECT action, result FROM audit_logs WHERE action LIKE 'telegram.command.%' ORDER BY created_at")
    assert [(a["action"], a["result"]) for a in audit] == [
        ("telegram.command.pause", "denied"), ("telegram.command.pause", "success"), ("telegram.command.resume", "success")]


async def test_info_commands_make_no_model_calls(tg):
    gw, post, _, _ = await tg["make"]()
    for i, cmd in enumerate(["/start", "/help", "/whoami", "/status", "/bogus"]):
        await post("athena", upd(80 + i, cmd))
    out = texts(tg["fake"])
    assert out[0].startswith("Hi, I'm Athena") and "/reset" in out[1] and str(CEO) in out[2]
    assert "Status: idle" in out[3] and "Today: 0 model calls" in out[3] and out[4].startswith("Unknown command")
    assert tg["provider"].calls == []


# ---------------------------------------------------------------- limits and failures
async def test_rate_limit_per_user(tg):
    gw, post, _, _ = await tg["make"](per_minute=1, burst=2)
    for i in range(4):
        await post("arthur", upd(90 + i, f"msg {i}"))
    assert len(tg["provider"].calls) == 2
    assert texts(tg["fake"])[-1].startswith("Too many messages. Please wait")
    await post("arthur", upd(95, "friend's turn", user=FRIEND))       # separate bucket
    assert len(tg["provider"].calls) == 3


async def test_budget_exhausted_gives_clear_message(tg):
    gw, post, _, _ = await tg["make"]()
    await tg["pool"].execute("UPDATE agents SET daily_budget_usd = 0.000001 WHERE slug='arthur'")
    await post("arthur", upd(100, "expensive"))
    assert texts(tg["fake"])[-1].startswith("The AI budget is used up (agent daily)")
    assert tg["provider"].calls == []


async def test_without_model_provider_bot_still_answers_honestly(tg):
    gw, post, _, _ = await tg["make"](services_=None)
    await post("arthur", upd(110, "hello"))
    assert texts(tg["fake"]) == ["I can't answer yet: the AI model provider is not configured on the server."]
    await post("arthur", upd(111, "/status"))
    assert "Model provider: not configured" in texts(tg["fake"])[-1]


async def test_telegram_send_failure_leaves_update_unprocessed(tg):
    gw, post, _, _ = await tg["make"]()
    tg["fake"].fail["sendMessage"] = [(403, "Forbidden: bot was blocked by the user", None)]
    r = await post("arthur", upd(120, "hi"))
    assert r.status_code == 200
    assert await tg["pool"].fetchval("SELECT processed_at FROM telegram_updates WHERE update_id=120") is None


# ---------------------------------------------------------------- real app wiring
def test_app_startup_wires_gateway_from_environment(migrated_db, monkeypatch, tmp_path):
    fake = FakeTelegram()
    try:
        for k, v in {**bot_env(), "DATABASE_URL": migrated_db, "REDIS_URL": REDIS_URL,
                     "TELEGRAM_API_BASE_URL": fake.url, "TELEGRAM_CEO_USER_ID": str(CEO),
                     "HERMES_HOME_ROOT": str(tmp_path)}.items():
            monkeypatch.setenv(k, v)
        from app.main import create_app
        with TestClient(create_app()) as c:
            comps = {x["name"]: x for x in c.get("/health").json()["components"]}
            assert comps["telegram"]["status"] == "ok" and comps["telegram"]["detail"].startswith("2/10 bots configured")
            assert c.post("/telegram/webhook/arthur", json=upd(1, "hi")).status_code == 401
            r = c.post("/telegram/webhook/arthur", json=upd(1, "hi"),
                       headers={"x-telegram-bot-api-secret-token": SECRETS["arthur"]})
            assert r.status_code == 200
            end = time.time() + 10
            while not fake.sent() and time.time() < end:
                time.sleep(0.05)
        # no ANTHROPIC_API_KEY in tests: the bot says so instead of pretending
        assert [m["text"] for m in fake.sent()] == [
            "I can't answer yet: the AI model provider is not configured on the server."]
    finally:
        fake.close()
