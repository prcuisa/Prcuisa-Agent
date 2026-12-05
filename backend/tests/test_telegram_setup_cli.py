"""Onboarding CLI against the fake Telegram API."""
import asyncpg

from app.cli.telegram_setup import parse_args, run
from tests.fake_telegram import FakeTelegram, fake_token

SECRET = "c" * 40


def env_for(*slugs):
    env = {}
    for i, slug in enumerate(slugs):
        env[f"TELEGRAM_BOT_TOKEN_{slug.upper()}"] = fake_token(i + 1, slug)
        env[f"TELEGRAM_WEBHOOK_SECRET_{slug.upper()}"] = SECRET
    return env


async def test_check_reports_missing_and_unregistered(monkeypatch, capsys):
    fake = FakeTelegram()
    monkeypatch.setenv("TELEGRAM_API_BASE_URL", fake.url)
    try:
        code = await run(parse_args([]), environ=env_for("arthur", "sage"))
    finally:
        fake.close()
    out = capsys.readouterr().out
    assert code == 1                                            # webhooks not registered yet
    assert "nova     missing_token    set TELEGRAM_BOT_TOKEN_NOVA" in out
    assert "webhook is not set, expected https://api.prcuisa.com/telegram/webhook/sage" in out
    assert "TELEGRAM_CEO_USER_ID is not set" in out
    assert {c["method"] for c in fake.calls} == {"getMe", "getWebhookInfo"}    # read-only
    assert fake_token(1, "arthur") not in out and SECRET not in out


async def test_register_requires_yes_then_registers_and_check_passes(monkeypatch, capsys):
    fake = FakeTelegram()
    monkeypatch.setenv("TELEGRAM_API_BASE_URL", fake.url)
    monkeypatch.setenv("TELEGRAM_CEO_USER_ID", "111")
    env = env_for("arthur", "sage")
    try:
        assert await run(parse_args(["--register"]), environ=env) == 2
        assert fake.calls == []
        assert await run(parse_args(["--register", "--yes"]), environ=env) == 0
        wh = fake.webhooks[fake_token(1, "arthur")]
        assert wh == {"url": "https://api.prcuisa.com/telegram/webhook/arthur", "secret_token": SECRET,
                      "allowed_updates": ["message"], "drop_pending_updates": True, "max_connections": 10}
        assert any(c["method"] == "setMyCommands" for c in fake.calls)
        assert await run(parse_args(["--check"]), environ=env) == 0
        assert await run(parse_args(["--delete-webhook", "--yes", "--agent", "sage"]), environ=env) == 0
        assert fake_token(2, "sage") not in fake.webhooks
    finally:
        fake.close()
    assert SECRET not in capsys.readouterr().out


async def test_register_refuses_plain_http(monkeypatch):
    monkeypatch.setenv("PUBLIC_API_BASE_URL", "http://insecure.example")
    assert await run(parse_args(["--register", "--yes"]), environ=env_for("arthur")) == 2


async def test_record_writes_channel_status(migrated_db, monkeypatch):
    fake = FakeTelegram()
    monkeypatch.setenv("TELEGRAM_API_BASE_URL", fake.url)
    monkeypatch.setenv("DATABASE_URL", migrated_db)
    env = env_for("arthur")
    fake.usernames[fake_token(1, "arthur")] = "prcuisa_arthur_bot"
    fake.webhooks[fake_token(1, "arthur")] = {"url": "https://api.prcuisa.com/telegram/webhook/arthur",
                                               "allowed_updates": ["message"]}
    try:
        assert await run(parse_args(["--record"]), environ=env) == 0
    finally:
        fake.close()
    conn = await asyncpg.connect(migrated_db)
    rows = {r["slug"]: r for r in await conn.fetch(
        "SELECT a.slug, c.status::text, c.bot_username, c.last_error FROM agent_channels c JOIN agents a ON a.id=c.agent_id")}
    await conn.close()
    assert rows["arthur"]["status"] == "connected" and rows["arthur"]["bot_username"] == "prcuisa_arthur_bot"
    assert rows["nova"]["status"] == "unconfigured" and rows["nova"]["last_error"] is None
