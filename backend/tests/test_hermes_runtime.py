"""Hermes adapter: contract tests against the installed hermes-agent, plus real end-to-end runs against a
local fake Anthropic server with network egress monitoring."""
import inspect
import socket
from decimal import Decimal
from uuid import uuid4

import pytest

from app.agents.definitions import load_definitions
from app.agents.registry import AgentProfile
from app.config import REPO_ROOT
from app.models.budget import AgentBudget, BudgetExceeded, BudgetGuard
from app.models.pricing import PriceBook
from app.models.types import CallContext, Message
from app.repositories.memory import InMemoryUsageStore
from app.runtime.base import AgentRunRequest, RuntimeUnavailable
from app.runtime.hermes import REQUIRED_AIAGENT_ARGS, HermesRuntimeAdapter, hermes_config
from tests.factories import TIERS
from tests.fake_anthropic import FakeAnthropic

pytest.importorskip("run_agent", reason="hermes extra not installed")
DEFS = load_definitions(REPO_ROOT / "agents")
ORG = uuid4()
# A dotted, non-private hostname so Hermes treats the endpoint like api.anthropic.com (no local-server probes).
PUBLIC_LIKE_HOST = "model-api.prcuisa-test.com"


def public_url(fake: FakeAnthropic) -> str:
    return f"http://{PUBLIC_LIKE_HOST}:{fake.server.server_port}"


def profile(slug="arthur", toolsets=None, budget="5"):
    d = DEFS[slug]
    return AgentProfile(id=uuid4(), organization_id=ORG, slug=slug, name=d.name, status="idle", tier="default",
                        model_id_override=None, system_prompt=f"PRCUISA-SYSTEM-PROMPT for {d.name}",
                        hermes_toolsets=d.hermes_toolsets if toolsets is None else toolsets,
                        budget=AgentBudget(Decimal(budget), Decimal("100")), daily_run_limit=100, definition=d)


def adapter(tmp_path, base_url, api_key="sk-ant-test-fake", usage=None, **kw):
    usage = usage or InMemoryUsageStore()
    return HermesRuntimeAdapter(
        api_key=api_key, base_url=base_url, home_root=tmp_path / "hermes", tier_models=TIERS,
        prices=PriceBook.from_settings(None), usage=usage,
        budget=BudgetGuard(usage, org_daily_usd=Decimal(20), org_monthly_usd=Decimal(400), tz="Asia/Jakarta"),
        max_iterations=3, run_timeout_s=60, **kw), usage


@pytest.fixture
def egress(monkeypatch):
    """Record (and block) any DNS lookup or connection that is not loopback."""
    seen = []
    real_connect, real_gai = socket.socket.connect, socket.getaddrinfo

    def connect(self, addr):
        host = addr[0] if isinstance(addr, tuple) else str(addr)
        if host not in ("127.0.0.1", "::1", "localhost") and not str(host).startswith("/"):
            seen.append(("connect", host))
            raise ConnectionRefusedError(f"egress blocked in test: {host}")
        return real_connect(self, addr)

    def gai(host, *a, **k):
        if host == PUBLIC_LIKE_HOST:   # production-like hostname mapped to the local fake server
            return real_gai("127.0.0.1", *a, **k)
        if host not in ("127.0.0.1", "::1", "localhost", None):
            seen.append(("dns", host))
            raise socket.gaierror(f"egress blocked in test: {host}")
        return real_gai(host, *a, **k)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket, "getaddrinfo", gai)
    for k in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(k, raising=False)
    return seen


def assert_only_expected_requests(fake: FakeAnthropic) -> None:
    """Every POST is the Messages API; the only other calls allowed are read-only model listings
    (Hermes 0.19.0 fetches model metadata after a turn; on the real API that is the Models API)."""
    for r in fake.requests:
        if r["body"] is not None:
            assert r["path"] == "/v1/messages", r["path"]
        else:
            assert r["path"] in ("/v1/models", "/models"), f"unexpected Hermes request: GET {r['path']}"


# ---------------------------------------------------------------- contract with the installed version
def test_aiagent_constructor_contract():
    from run_agent import AIAgent
    params = inspect.signature(AIAgent.__init__).parameters
    missing = [a for a in REQUIRED_AIAGENT_ARGS if a not in params]
    assert not missing, f"hermes-agent API changed; missing args: {missing}"
    rc = inspect.signature(AIAgent.run_conversation).parameters
    assert {"user_message", "system_message", "conversation_history", "task_id"} <= set(rc)


def test_toolset_semantics_none_vs_empty():
    """Guards the reason we never pass None: None = every tool, [] = no tools."""
    import model_tools as mt
    assert len(mt.get_tool_definitions(enabled_toolsets=None, quiet_mode=True)) > 0
    assert mt.get_tool_definitions(enabled_toolsets=[], quiet_mode=True) == []


def test_dangerous_commands_fail_closed_under_our_settings(tmp_path):
    from hermes_constants import reset_hermes_home_override, set_hermes_home_override
    from tools.approval import check_dangerous_command
    a, _ = adapter(tmp_path, "http://127.0.0.1:9")
    home = a.prepare_home("atlas")
    token = set_hermes_home_override(str(home))
    try:
        verdict = check_dangerous_command("rm -rf /", "local")
    finally:
        reset_hermes_home_override(token)
    assert verdict["approved"] is False, verdict


def test_locked_down_config_is_loaded_by_hermes(tmp_path):
    from hermes_cli.config import load_config
    from hermes_constants import reset_hermes_home_override, set_hermes_home_override
    a, _ = adapter(tmp_path, "http://127.0.0.1:9")
    token = set_hermes_home_override(str(a.prepare_home("athena")))
    try:
        cfg = load_config()
    finally:
        reset_hermes_home_override(token)
    assert cfg["compression"]["enabled"] is False and cfg["memory"]["memory_enabled"] is False
    assert cfg["security"]["allow_lazy_installs"] is False and cfg["approvals"]["cron_mode"] == "deny"
    assert all(cfg["auxiliary"][t]["provider"] == "anthropic" for t in hermes_config("x")["auxiliary"])
    assert "api_key" not in str(hermes_config("x")).lower().replace("api_key\": \"\"", "")


def test_workspace_toolsets_disabled_by_default(tmp_path):
    a, _ = adapter(tmp_path, "http://127.0.0.1:9")
    assert a.effective_toolsets(("file", "terminal", "web")) == ["web"]
    assert a.effective_toolsets(()) == []
    b, _ = adapter(tmp_path, "http://127.0.0.1:9", allow_workspace_tools=True)
    assert b.effective_toolsets(("file", "terminal")) == ["file", "terminal"]


async def test_refuses_to_run_without_explicit_api_key(tmp_path):
    a, _ = adapter(tmp_path, "http://127.0.0.1:9", api_key=None)
    with pytest.raises(RuntimeUnavailable, match="refusing"):
        await a.run(AgentRunRequest(ctx=CallContext(organization_id=ORG), agent=profile(), user_message="hi"))


async def test_budget_checked_before_hermes_runs(tmp_path):
    fake = FakeAnthropic()
    try:
        a, _ = adapter(tmp_path, fake.url)
        with pytest.raises(BudgetExceeded):
            await a.run(AgentRunRequest(ctx=CallContext(organization_id=ORG, agent_id=uuid4()),
                                        agent=profile(budget="0.10"), user_message="hi"))
        assert fake.requests == []
    finally:
        fake.close()


# ---------------------------------------------------------------- real Hermes, fake model server
async def test_real_hermes_run_end_to_end(tmp_path, egress):
    fake = FakeAnthropic(reply="Arthur here: plan ready.", input_tokens=1000, output_tokens=200)
    try:
        a, usage = adapter(tmp_path, public_url(fake))
        agent = profile("arthur")
        ctx = CallContext(organization_id=ORG, agent_id=agent.id, run_id=uuid4(), request_id="r1")
        res = await a.run(AgentRunRequest(ctx=ctx, agent=agent, user_message="Status please",
                                          history=(Message("user", "earlier q"), Message("assistant", "earlier a"))))
    finally:
        fake.close()

    assert res.completed, res.error
    assert res.text == "Arthur here: plan ready." and res.runtime == "hermes"
    msgs = [r for r in fake.requests if r["path"].startswith("/v1/messages")]
    assert_only_expected_requests(fake)
    body, headers = msgs[0]["body"], {k.lower(): v for k, v in msgs[0]["headers"].items()}
    assert body["model"] == "claude-sonnet-5-5"
    assert headers.get("x-api-key") == "sk-ant-test-fake" or headers.get("authorization", "").endswith("sk-ant-test-fake")
    assert "PRCUISA-SYSTEM-PROMPT for Arthur" in str(body.get("system"))
    assert not body.get("tools"), "Arthur has no Hermes toolsets: no tools must be sent"
    contents = str(body["messages"])
    assert "earlier q" in contents and "Status please" in contents
    # accounting with OUR price book
    assert res.usage.input_tokens >= 1000 and res.cost_usd > 0
    (_, rec), = usage.records
    assert rec.success and rec.model_id == "claude-sonnet-5-5" and rec.ctx.run_id == ctx.run_id
    # per-agent workspace isolation
    assert (tmp_path / "hermes" / "arthur" / "config.yaml").is_file()
    # no traffic anywhere except the fake model server
    assert egress == [], f"unexpected egress attempts: {egress}"


async def test_two_agents_get_separate_workspaces(tmp_path, egress):
    fake = FakeAnthropic()
    try:
        a, _ = adapter(tmp_path, public_url(fake))
        for slug in ("nova", "ledger"):
            r = await a.run(AgentRunRequest(ctx=CallContext(organization_id=ORG, run_id=uuid4()),
                                            agent=profile(slug), user_message="hi"))
            assert r.completed, r.error
    finally:
        fake.close()
    homes = sorted(p.name for p in (tmp_path / "hermes").iterdir() if p.is_dir())
    assert homes == ["ledger", "nova"]
    assert_only_expected_requests(fake)
    assert sum(r["path"] == "/v1/messages" for r in fake.requests) == 2
    systems = [str(r["body"].get("system")) for r in fake.requests if r["body"] is not None]
    assert any("Nova" in s for s in systems) and any("Ledger" in s for s in systems)
    assert egress == []


async def test_conversation_content_stays_out_of_logs(tmp_path, egress, caplog):
    """Hermes logs turn previews (user message snippets) at INFO into a process-wide agent.log under the
    ROOT HERMES_HOME, shared by every agent. Our adapter keeps Hermes loggers at WARNING and writes the
    locked-down config at the root too, so no conversation content reaches logs."""
    import logging
    secret_phrase = "CONFIDENTIAL-PROJECT-ZEBRA-42"
    fake = FakeAnthropic(reply="noted")
    caplog.set_level(logging.DEBUG)  # root at DEBUG, as with LOG_LEVEL=DEBUG
    try:
        a, _ = adapter(tmp_path, public_url(fake))
        r = await a.run(AgentRunRequest(ctx=CallContext(organization_id=ORG, run_id=uuid4()),
                                        agent=profile("sage"), user_message=f"remember {secret_phrase}"))
        assert r.completed, r.error
    finally:
        fake.close()
    assert (tmp_path / "hermes" / "config.yaml").is_file(), "root config must exist for process-level Hermes state"
    leaked = [rec.getMessage() for rec in caplog.records if secret_phrase in rec.getMessage()]
    assert leaked == [], f"conversation content in logs: {leaked}"
    for path in (tmp_path / "hermes").rglob("*.log"):
        assert secret_phrase not in path.read_text(errors="ignore"), path
    assert egress == []


# ---------------------------------------------------------------- Phase 6: reservations around Hermes runs
def _fake_factory(sleep_s: float):
    import time as _t

    class Agent:
        session_input_tokens = 100
        session_output_tokens = 10

        def __init__(self, **kw):
            pass

        def run_conversation(self, **kw):
            _t.sleep(sleep_s)
            return {"final_response": "done", "completed": True}

    return lambda: (Agent, lambda home: None, lambda token: None)


def _adapter_with(tmp_path, factory, timeout):
    usage = InMemoryUsageStore()
    return HermesRuntimeAdapter(
        api_key="sk-ant-test-fake", base_url="http://127.0.0.1:9", home_root=tmp_path / "hermes", tier_models=TIERS,
        prices=PriceBook.from_settings(None), usage=usage,
        budget=BudgetGuard(usage, org_daily_usd=Decimal(20), org_monthly_usd=Decimal(400), tz="Asia/Jakarta"),
        max_iterations=3, run_timeout_s=timeout, factory=factory), usage


async def test_hermes_releases_reservation_after_a_finished_run(tmp_path):
    a, usage = _adapter_with(tmp_path, _fake_factory(0), timeout=10)
    res = await a.run(AgentRunRequest(ctx=CallContext(organization_id=ORG), agent=profile(), user_message="hi"))
    assert res.completed and usage.reservations == {} and len(usage.records) == 1


async def test_hermes_keeps_reservation_when_the_run_times_out(tmp_path):
    a, usage = _adapter_with(tmp_path, _fake_factory(1.0), timeout=0.2)
    res = await a.run(AgentRunRequest(ctx=CallContext(organization_id=ORG), agent=profile(), user_message="hi"))
    assert not res.completed and "exceeded" in res.error
    assert len(usage.reservations) == 1   # the thread may still be spending; the hold expires on its own
