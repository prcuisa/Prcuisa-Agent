"""Phase 2 integration: registry + sessions + runner + router + Hermes against the real migrated schema."""
from decimal import Decimal

import asyncpg
import pytest

from app.agents.definitions import load_definitions
from app.agents.registry import AgentUnavailable
from app.config import REPO_ROOT, Settings
from app.core.container import build_services
from app.models.budget import BudgetExceeded
from app.models.providers.scripted import ScriptedProvider
from app.runtime.runner import RunLimitExceeded, TurnInput
from tests.fake_anthropic import FakeAnthropic
from tests.test_hermes_runtime import PUBLIC_LIKE_HOST, egress  # noqa: F401  (fixture re-export)

DEFS = load_definitions(REPO_ROOT / "agents")


@pytest.fixture
async def env(migrated_db, tmp_path, monkeypatch):
    pool = await asyncpg.create_pool(migrated_db, min_size=1, max_size=4)
    org = await pool.fetchval("SELECT id FROM organizations WHERE slug='prcuisa'")
    replies = []
    provider = ScriptedProvider(lambda m, s, msgs: replies.pop(0) if replies else f"reply from {m}")
    monkeypatch.setenv("HERMES_HOME_ROOT", str(tmp_path / "hermes"))

    def make(mode="auto", provider_=provider, **env_overrides):
        for k, v in env_overrides.items():
            monkeypatch.setenv(k, v)
        return build_services(Settings(), pool, DEFS, provider=provider_, runtime_mode=mode)

    yield {"pool": pool, "org": org, "make": make, "provider": provider, "replies": replies}
    await pool.close()


async def test_registry_reads_all_ten_from_db(env):
    svc = env["make"]()
    agents = await svc.registry.list(env["org"])
    assert [a.slug for a in agents][:3] == ["arthur", "athena", "nova"] and len(agents) == 10
    arthur = agents[0]
    assert arthur.tier == "strong" and "Chief of Staff" in arthur.system_prompt and arthur.budget.daily_usd == Decimal("5")


async def test_full_turn_persists_conversation_usage_run_and_audit(env):
    svc, pool, org = env["make"](), env["pool"], env["org"]
    arthur = await svc.registry.get(org, "arthur")
    sid = await svc.sessions.get_or_create(org, arthur.id, "chat-ceo")
    env["replies"].extend(["First answer", "Second answer"])
    r1 = await svc.runner.run_turn(TurnInput(org, "arthur", "What is our status?", session_id=sid, request_id="rq1"))
    assert r1.text == "First answer" and r1.runtime == "direct" and r1.model_id == "claude-opus-5-5"
    await svc.runner.run_turn(TurnInput(org, "arthur", "And next steps?", session_id=sid))
    # second call carried the first exchange as history
    second_call = env["provider"].calls[-1]["messages"]
    assert [m.content for m in second_call] == ["What is our status?", "First answer", "And next steps?"]

    assert await pool.fetchval("SELECT count(*) FROM agent_messages WHERE session_id=$1", sid) == 4
    runs = await pool.fetch("SELECT status::text, runtime, request_id FROM agent_runs WHERE agent_id=$1 ORDER BY started_at", arthur.id)
    assert [r["status"] for r in runs] == ["succeeded", "succeeded"] and runs[0]["request_id"] == "rq1"
    usage = await pool.fetch("SELECT model_id, estimated_cost_usd, run_id, success FROM model_usage WHERE agent_id=$1", arthur.id)
    assert len(usage) == 2 and all(u["success"] and u["run_id"] for u in usage) and usage[0]["estimated_cost_usd"] > 0
    audit = await pool.fetch("SELECT action, result FROM audit_logs WHERE agent_id=$1", arthur.id)
    assert [(a["action"], a["result"]) for a in audit] == [("agent.run", "success")] * 2
    assert await pool.fetchval("SELECT last_active_at IS NOT NULL FROM agents WHERE id=$1", arthur.id)


async def test_sessions_are_isolated_per_agent(env):
    svc, org = env["make"](), env["org"]
    arthur, athena = await svc.registry.get(org, "arthur"), await svc.registry.get(org, "athena")
    s_arthur = await svc.sessions.get_or_create(org, arthur.id, "same-telegram-chat")
    s_athena = await svc.sessions.get_or_create(org, athena.id, "same-telegram-chat")
    assert s_arthur != s_athena
    assert await svc.sessions.get_or_create(org, arthur.id, "same-telegram-chat") == s_arthur   # idempotent
    await svc.runner.run_turn(TurnInput(org, "athena", "SECRET research question", session_id=s_athena))
    assert await svc.sessions.history(arthur.id, s_arthur) == ()
    # even with athena's session id, arthur's agent id yields nothing
    assert await svc.sessions.history(arthur.id, s_athena) == ()
    # and the DB refuses to attach a message to another agent's session
    with pytest.raises(asyncpg.ForeignKeyViolationError):
        await svc.sessions.append(org, arthur.id, s_athena, "user", "cross-agent write")


async def test_paused_agent_is_refused_and_audited(env):
    svc, pool, org = env["make"](), env["pool"], env["org"]
    await pool.execute("UPDATE agents SET status='paused' WHERE slug='echo'")
    with pytest.raises(AgentUnavailable):
        await svc.runner.run_turn(TurnInput(org, "echo", "write a post"))
    assert env["provider"].calls == []
    row = await pool.fetchrow("SELECT action, result FROM audit_logs ORDER BY id DESC LIMIT 1")
    assert (row["action"], row["result"]) == ("agent.run", "denied")


async def test_agent_budget_from_db_blocks_spend(env):
    svc, pool, org = env["make"](), env["pool"], env["org"]
    await pool.execute("UPDATE agents SET daily_budget_usd = 0.0001 WHERE slug='ledger'")
    with pytest.raises(BudgetExceeded, match="agent daily"):
        await svc.runner.run_turn(TurnInput(org, "ledger", "cost report"))
    assert env["provider"].calls == []
    assert await pool.fetchval("SELECT status::text FROM agent_runs ORDER BY started_at DESC LIMIT 1") == "failed"
    results = [r["result"] for r in await pool.fetch("SELECT result FROM audit_logs ORDER BY id")]
    assert results == ["denied", "denied"]   # model.call denied + agent.run denied


async def test_daily_run_limit(env):
    svc, pool, org = env["make"](), env["pool"], env["org"]
    await pool.execute("UPDATE agents SET daily_run_limit = 1 WHERE slug='sage'")
    await svc.runner.run_turn(TurnInput(org, "sage", "first"))
    with pytest.raises(RunLimitExceeded):
        await svc.runner.run_turn(TurnInput(org, "sage", "second"))


async def test_task_cost_is_accumulated(env):
    svc, pool, org = env["make"](), env["pool"], env["org"]
    nova = await svc.registry.get(org, "nova")
    task = await pool.fetchval("INSERT INTO tasks (organization_id, created_by_type, title, assigned_agent_id) "
                               "VALUES ($1,'user','PRD',$2) RETURNING id", org, nova.id)
    r = await svc.runner.run_turn(TurnInput(org, "nova", "Draft the PRD", task_id=task))
    assert await pool.fetchval("SELECT cost_spent_usd FROM tasks WHERE id=$1", task) == r.cost_usd > 0


async def test_hermes_unavailable_falls_back_to_direct(env):
    svc, pool, org = env["make"](mode="hermes"), env["pool"], env["org"]   # no API key -> Hermes refuses
    r = await svc.runner.run_turn(TurnInput(org, "athena", "research this"))
    assert r.runtime == "direct" and r.completed and "Hermes unavailable" in r.warnings[0]
    actions = [a["action"] for a in await pool.fetch("SELECT action FROM audit_logs ORDER BY id")]
    assert actions == ["runtime.fallback", "agent.run"]


async def test_auto_mode_uses_direct_when_agent_has_no_usable_tools(env):
    svc = env["make"]()
    atlas = await svc.registry.get(env["org"], "atlas")          # file/terminal, but workspace tools are off
    arthur = await svc.registry.get(env["org"], "arthur")
    assert svc.runner.select_runtime(atlas).name == "direct"
    assert svc.runner.select_runtime(arthur).name == "direct"


async def test_real_hermes_through_runner_and_postgres(env, egress):  # noqa: F811
    fake = FakeAnthropic(reply="Nova via Hermes", input_tokens=500, output_tokens=100)
    try:
        svc = env["make"](mode="hermes", ANTHROPIC_API_KEY="sk-ant-test-fake",
                          PRCUISA_ANTHROPIC_BASE_URL=f"http://{PUBLIC_LIKE_HOST}:{fake.server.server_port}")
        org, pool = env["org"], env["pool"]
        nova = await svc.registry.get(org, "nova")
        sid = await svc.sessions.get_or_create(org, nova.id, "chat-1")
        r = await svc.runner.run_turn(TurnInput(org, "nova", "Outline an MVP", session_id=sid))
    finally:
        fake.close()
    assert r.runtime == "hermes" and r.text == "Nova via Hermes", r.error
    row = await pool.fetchrow("SELECT runtime, status::text FROM agent_runs WHERE agent_id=$1", nova.id)
    assert (row["runtime"], row["status"]) == ("hermes", "succeeded")
    u = await pool.fetchrow("SELECT input_tokens, output_tokens, estimated_cost_usd FROM model_usage WHERE agent_id=$1", nova.id)
    assert u["input_tokens"] == 500 and u["output_tokens"] == 100
    assert u["estimated_cost_usd"] == Decimal("0.002000")     # 500 x $2/M + 100 x $10/M
    assert egress == []
