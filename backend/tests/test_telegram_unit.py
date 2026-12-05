"""Phase 3 unit tests: bot configuration, message splitting, command parsing, access policy, API client, redaction."""
import logging

import pytest

from app.agents.definitions import load_definitions
from app.config import REPO_ROOT
from app.core.logging import redact_text
from app.telegram.bots import load_bots, webhook_url
from app.telegram.client import TelegramAPIError, TelegramClient
from app.telegram.gateway import AccessPolicy, parse_command
from app.telegram.text import TELEGRAM_MAX, split_message, utf16_len
from tests.fake_telegram import FakeTelegram, fake_token

DEFS = load_definitions(REPO_ROOT / "agents")
SECRET = "s" * 40


# ---------------------------------------------------------------- bot configuration
def test_no_env_means_no_bots_and_every_agent_reported():
    bots, statuses = load_bots(DEFS, {})
    assert bots == {} and len(statuses) == 10 and {s.state for s in statuses} == {"missing_token"}
    assert {s.token_env for s in statuses} == {f"TELEGRAM_BOT_TOKEN_{slug.upper()}" for slug in DEFS}


def test_bot_states_are_validated():
    env = {
        "TELEGRAM_BOT_TOKEN_ARTHUR": fake_token(1, "arthur"), "TELEGRAM_WEBHOOK_SECRET_ARTHUR": SECRET,
        "TELEGRAM_BOT_TOKEN_ATHENA": "not-a-token", "TELEGRAM_WEBHOOK_SECRET_ATHENA": SECRET,
        "TELEGRAM_BOT_TOKEN_NOVA": fake_token(3, "nova"),                                   # no secret
        "TELEGRAM_BOT_TOKEN_ATLAS": fake_token(4, "atlas"), "TELEGRAM_WEBHOOK_SECRET_ATLAS": "short",
        "TELEGRAM_BOT_TOKEN_PIXEL": fake_token(5, "pixel"), "TELEGRAM_WEBHOOK_SECRET_PIXEL": "bad secret!" * 4,
        "TELEGRAM_BOT_TOKEN_ECHO": fake_token(1, "arthur"), "TELEGRAM_WEBHOOK_SECRET_ECHO": SECRET,  # same bot twice
    }
    bots, statuses = load_bots(DEFS, env)
    state = {s.slug: s.state for s in statuses}
    assert state["arthur"] == "configured" and state["athena"] == "invalid_token"
    assert state["nova"] == "missing_secret" and state["atlas"] == "invalid_secret"
    assert state["pixel"] == "invalid_secret" and state["echo"] == "duplicate_token"
    assert list(bots) == ["arthur"]
    assert fake_token(1, "arthur") not in repr(bots["arthur"]) and SECRET not in repr(bots["arthur"])


def test_webhook_url():
    assert webhook_url("https://api.prcuisa.com/", "sage") == "https://api.prcuisa.com/telegram/webhook/sage"


# ---------------------------------------------------------------- splitting
def test_short_text_is_one_chunk_and_empty_is_none():
    assert split_message("hello") == ["hello"]
    assert split_message("   \n ") == []


def test_long_text_splits_on_paragraphs_within_limit():
    paras = [f"Paragraph {i}. " + "word " * 300 for i in range(6)]
    text = "\n\n".join(paras)
    chunks = split_message(text)
    assert len(chunks) > 1 and all(utf16_len(c) <= TELEGRAM_MAX for c in chunks)
    assert all(c.startswith("Paragraph") for c in chunks)            # cut at paragraph boundaries
    assert "".join(c.replace(" ", "").replace("\n", "") for c in chunks) == text.replace(" ", "").replace("\n", "")


def test_emoji_counted_as_utf16_and_never_cut_in_half():
    text = "😀" * 3000                                                    # 6000 UTF-16 units, no spaces
    chunks = split_message(text)
    assert all(utf16_len(c) <= TELEGRAM_MAX for c in chunks)
    assert "".join(chunks) == text


def test_unbroken_text_is_hard_cut():
    chunks = split_message("x" * 10000)
    assert [len(c) for c in chunks] == [4096, 4096, 1808]


def test_chunk_cap_truncates_with_notice():
    chunks = split_message("word " * 20000, max_chunks=3)
    assert len(chunks) == 3 and chunks[-1].endswith("See the dashboard for the full text.]")
    assert utf16_len(chunks[-1]) <= TELEGRAM_MAX


# ---------------------------------------------------------------- commands and access
@pytest.mark.parametrize("text,expected", [
    ("/start", ("start", "")), ("/STATUS now", ("status", "now")), ("/help@arthur_bot", ("help", "")),
    ("/help@other_bot", None), ("hello", None), ("/", None), ("/<script>", None),
])
def test_parse_command(text, expected):
    assert parse_command(text, "arthur_bot") == expected


def test_access_policy():
    p = AccessPolicy(ceo_user_id=42, allowed_user_ids=frozenset({42, 7}))
    assert p.is_allowed(42) and p.is_allowed(7) and not p.is_allowed(8)
    assert p.is_admin(42) and not p.is_admin(7)
    assert not AccessPolicy(None, frozenset()).is_admin(0)


# ---------------------------------------------------------------- client
async def _nosleep(_):
    return None


async def test_client_sends_plain_text_and_maps_errors():
    fake = FakeTelegram()
    token = fake_token(9, "ledger")
    client = TelegramClient(token, base_url=fake.url, sleep=_nosleep)
    try:
        await client.send_message(55, "hi *there*", reply_to_message_id=3)
        call = fake.calls[-1]
        assert call["token"] == token and call["method"] == "sendMessage"
        assert "parse_mode" not in call["params"] and call["params"]["link_preview_options"] == {"is_disabled": True}
        assert call["params"]["reply_parameters"]["message_id"] == 3

        fake.fail["sendMessage"] = [(429, "Too Many Requests: retry after 1", 1)]
        await client.send_message(55, "retried")                         # one retry after 429
        assert [c["method"] for c in fake.calls[-2:]] == ["sendMessage", "sendMessage"]

        fake.fail["sendMessage"] = [(403, "Forbidden: bot was blocked by the user", None)]
        with pytest.raises(TelegramAPIError) as ei:
            await client.send_message(55, "blocked")
        assert ei.value.error_code == 403 and token not in str(ei.value)
    finally:
        await client.aclose()
        fake.close()


async def test_network_error_does_not_leak_token():
    token = fake_token(8, "orbit")
    client = TelegramClient(token, base_url="http://127.0.0.1:9", sleep=_nosleep)
    with pytest.raises(TelegramAPIError) as ei:
        await client.get_me()
    assert token not in str(ei.value) and "network error" in str(ei.value) and token not in repr(client)
    await client.aclose()


def test_tokens_redacted_from_log_text_and_httpx_quiet():
    from app.core.logging import configure_logging
    url = f"https://api.telegram.org/bot{fake_token(2, 'nova')}/sendMessage"
    assert fake_token(2, "nova") not in redact_text(url) and "[REDACTED]" in redact_text(url)
    assert "sk-ant-" not in redact_text("key sk-ant-api03-abcdefghijk")
    configure_logging("DEBUG")
    assert logging.getLogger("httpx").level == logging.WARNING
