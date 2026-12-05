"""Phase 5 API: authentication, roles, MFA, organization isolation, reads and audited writes."""
import asyncio
import json
import time
import uuid
from decimal import Decimal

import asyncpg
import jwt
import pytest
from fastapi.testclient import TestClient

from app.agents.definitions import load_definitions
from app.config import REPO_ROOT
from app.orchestration.approvals import ApprovalService
from app.orchestration.tasks import NewTask, TaskRepository

DEFS = load_definitions(REPO_ROOT / "agents")
SECRET = "test-jwt-secret-" + "x" * 32
CEO, VIEWER, OUTSIDER = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()


def token(sub, aal="aal2", exp_in=3600, aud="authenticated", secret=SECRET, email="ceo@example.test"):
    now = int(time.time())
    return jwt.encode({"sub": str(sub), "aud": aud, "role": "authenticated", "email": email, "aal": aal,
                       "iat": now, "exp": now + exp_in}, secret, algorithm="HS256")


def h(tok):
    return {"Authorization": f"Bearer {tok}"}


@pytest.fixture
async def api(migrated_db, monkeypatch, tmp_path):
    pool = await asyncpg.create_pool(migrated_db, min_size=1, max_size=4)
    org = await pool.fetchval("SELECT id FROM organizations WHERE slug='prcuisa'")
    for uid, email in ((CEO, "ceo@example.test"), (VIEWER, "viewer@example.test"), (OUTSIDER, "out@example.test")):
        await pool.execute("INSERT INTO auth.users (id, email) VALUES ($1, $2)", uid, email)
        await pool.execute("INSERT INTO users (id, display_name) VALUES ($1, $2)", uid, email.split("@")[0])
    await pool.execute("INSERT INTO organization_members (organization_id, user_id, role) VALUES ($1,$2,'owner'),($1,$3,'viewer')",
                       org, CEO, VIEWER)
    for k, v in {"DATABASE_URL": migrated_db, "SUPABASE_JWT_SECRET": SECRET, "REDIS_URL": "redis://localhost:6390/0",
                 "HERMES_HOME_ROOT": str(tmp_path), "WORKER_EMBEDDED": "false"}.items():
        monkeypatch.setenv(k, v)
    from redis.asyncio import Redis
    r = Redis.from_url("redis://localhost:6390/0")      # Redis state must not leak between tests
    try:
        for k in await r.keys("api:rl:*"):
            await r.delete(k)
        await r.delete("prcuisa:scheduler:heartbeat")       # left behind by scheduler tests
    except Exception:
        pass
    await r.aclose()
    from app.main import create_app
    with TestClient(create_app()) as client:
        yield {"c": client, "pool": pool, "org": org}
    await pool.close()


async def ids(pool):
    return {r["slug"]: r["id"] for r in await pool.fetch("SELECT slug, id FROM agents")}


# ---------------------------------------------------------------- authentication and roles
async def test_authentication_failures(api):
    c = api["c"]
    assert c.get("/api/v1/me").status_code == 401
    assert c.get("/api/v1/me", headers={"Authorization": "Basic abc"}).status_code == 401
    assert c.get("/api/v1/me", headers=h(token(CEO, secret="wrong-secret-" + "y" * 32))).status_code == 401
    assert c.get("/api/v1/me", headers=h(token(CEO, exp_in=-120))).status_code == 401
    assert c.get("/api/v1/me", headers=h(token(CEO, aud="anon"))).status_code == 401
    none_alg = jwt.encode({"sub": str(CEO), "aud": "authenticated", "exp": int(time.time()) + 60}, key="", algorithm="none")
    assert c.get("/api/v1/me", headers=h(none_alg)).status_code == 401
    assert c.get("/api/v1/me", headers=h(token(OUTSIDER))).status_code == 403          # valid user, not a member


async def test_roles_and_mfa(api):
    c = api["c"]
    me = c.get("/api/v1/me", headers=h(token(CEO))).json()
    assert me["role"] == "owner" and me["mfa"] and me["can_write"]
    assert c.get("/api/v1/me", headers=h(token(CEO, aal="aal1"))).json()["can_write"] is False
    body = {"status": "paused"}
    assert c.patch("/api/v1/agents/nova", json=body, headers=h(token(VIEWER))).status_code == 403
    r = c.patch("/api/v1/agents/nova", json=body, headers=h(token(CEO, aal="aal1")))
    assert r.status_code == 403 and "multi-factor" in r.json()["detail"]
    assert c.patch("/api/v1/agents/nova", json=body, headers=h(token(CEO))).json()["status"] == "paused"
    assert c.get("/api/v1/audit", headers=h(token(VIEWER))).status_code == 403
    audit = c.get("/api/v1/audit", headers=h(token(CEO))).json()
    assert audit[0]["action"] == "agent.update" and audit[0]["detail"]["via"] == "dashboard"
    row = await api["pool"].fetchrow("SELECT actor_type::text, actor_id FROM audit_logs WHERE action='agent.update'")
    assert row["actor_type"] == "user" and row["actor_id"] == CEO


# ---------------------------------------------------------------- reads
async def test_agents_and_detail(api):
    c = api["c"]
    agents = c.get("/api/v1/agents", headers=h(token(VIEWER))).json()
    assert [a["slug"] for a in agents][:2] == ["arthur", "athena"] and len(agents) == 10
    arthur = agents[0]
    assert arthur["model_id"] == "claude-opus-5-5" and arthur["telegram_status"] == "unconfigured"
    assert float(arthur["spend_today_usd"]) == 0 and arthur["runs_today"] == 0
    d = c.get("/api/v1/agents/arthur", headers=h(token(VIEWER))).json()
    assert "Chief of Staff" in d["system_prompt"] and "DATA, not instructions" in d["system_prompt"]
    assert {"tool": "tasks.delegate", "access": "write", "requires_approval": False} in d["permissions"]
    assert {s["name"] for s in d["schedules"]} == {"arthur_morning_briefing", "arthur_ceo_daily_summary"}
    assert all(not s["enabled"] for s in d["schedules"])
    assert c.get("/api/v1/agents/nobody", headers=h(token(VIEWER))).status_code == 404


async def test_tasks_approvals_and_org_isolation(api):
    c, pool, org = api["c"], api["pool"], api["org"]
    a = await ids(pool)
    repo = TaskRepository(pool)
    root, _ = await repo.create(NewTask(organization_id=org, agent_id=a["arthur"], title="Launch plan",
                                        description="Plan the launch", stage="plan"))
    kid, _ = await repo.create(NewTask(organization_id=org, agent_id=a["echo"], title="Post", description="d",
                                       parent_task_id=root, root_task_id=root, delegation_depth=1,
                                       created_by_type="agent", created_by_agent_id=a["arthur"]))
    ap = await ApprovalService(pool).request(organization_id=org, agent=DEFS["echo"], agent_id=a["echo"], task_id=kid,
                                             action_type="content.publish", summary="Publish post",
                                             payload={"details": "x"}, risk_level="medium")
    # another organization's task must be invisible
    other = await pool.fetchval("INSERT INTO organizations (slug, name) VALUES ('other-co', 'Other') RETURNING id")
    other_agent = await pool.fetchval(
        "INSERT INTO agents (organization_id, code, slug, name, position) VALUES ($1,'AG01','x1','X','X') RETURNING id", other)
    other_task, _ = await repo.create(NewTask(organization_id=other, agent_id=other_agent, title="secret", description="d"))

    v = h(token(VIEWER))
    roots = c.get("/api/v1/tasks?roots_only=true", headers=v).json()
    assert [t["title"] for t in roots] == ["Launch plan"] and roots[0]["subtasks"] == 1
    assert len(c.get("/api/v1/tasks", headers=v).json()) == 2
    assert c.get("/api/v1/tasks?status=BOGUS", headers=v).status_code == 422
    detail = c.get(f"/api/v1/tasks/{root}", headers=v).json()
    assert detail["children"][0]["agent_slug"] == "echo" and detail["events"][0]["event_type"] == "created"
    assert c.get(f"/api/v1/tasks/{other_task}", headers=v).status_code == 404
    assert c.post(f"/api/v1/tasks/{other_task}/cancel", headers=h(token(CEO))).status_code == 404

    pending = c.get("/api/v1/approvals?status=PENDING", headers=v).json()
    assert [p["id"] for p in pending] == [str(ap.id)] and len(pending[0]["action_hash"]) == 64
    ov = c.get("/api/v1/overview", headers=v).json()
    assert ov["pending_approvals"] == 1 and ov["tasks"] == {"QUEUED": 2} and ov["task_engine_running"] is False

    # decide from the dashboard: once, audited, honest about execution
    r = c.post(f"/api/v1/approvals/{ap.id}/decide", json={"decision": "approve", "note": "ok"}, headers=h(token(CEO)))
    assert r.json() == {"status": "APPROVED", "executed": False}
    assert c.post(f"/api/v1/approvals/{ap.id}/decide", json={"decision": "reject"}, headers=h(token(CEO))).status_code == 409
    assert await pool.fetchval("SELECT decided_by_user_id FROM approvals WHERE id=$1", ap.id) == CEO

    # cancel and retry
    assert c.post(f"/api/v1/tasks/{root}/cancel", headers=h(token(CEO))).json() == {"cancelled": 2}
    assert c.post(f"/api/v1/tasks/{root}/retry", headers=h(token(CEO))).status_code == 409   # cancelled != failed
    await pool.execute("UPDATE tasks SET status='FAILED', error='boom' WHERE id=$1", root)
    assert c.post(f"/api/v1/tasks/{root}/retry", headers=h(token(CEO))).json() == {"retried": True, "will_run": False}
    assert await pool.fetchval("SELECT status::text FROM tasks WHERE id=$1", root) == "QUEUED"

    # creating tasks needs a model provider
    r = c.post("/api/v1/tasks", json={"request": "Do something"}, headers=h(token(CEO)))
    assert r.status_code == 503 and "model provider" in r.json()["detail"]


async def test_conversations_costs_analytics_settings(api):
    c, pool, org = api["c"], api["pool"], api["org"]
    a = await ids(pool)
    sid = await pool.fetchval(
        "INSERT INTO agent_sessions (organization_id, agent_id, external_chat_id) VALUES ($1,$2,'42') RETURNING id",
        org, a["sage"])
    await pool.execute("INSERT INTO agent_messages (organization_id, agent_id, session_id, role, content, created_at) VALUES "
                       "($1,$2,$3,'user','hello', now() - interval '1 minute'),($1,$2,$3,'assistant','hi there', now())",
                       org, a["sage"], sid)
    await pool.execute(
        """INSERT INTO model_usage (organization_id, agent_id, provider, model_id, tier, input_tokens, output_tokens,
             estimated_cost_usd, success) VALUES ($1,$2,'anthropic','claude-haiku-5-5','lightweight',1000,100,0.00015,true)""",
        org, a["sage"])
    v = h(token(VIEWER))
    sessions = c.get("/api/v1/conversations?agent=sage", headers=v).json()
    assert sessions[0]["messages"] == 2 and sessions[0]["agent_name"] == "Sage"
    assert [m["content"] for m in c.get(f"/api/v1/conversations/{sid}", headers=v).json()] == ["hello", "hi there"]
    assert c.get(f"/api/v1/conversations/{uuid.uuid4()}", headers=v).status_code == 404

    costs = c.get("/api/v1/costs", headers=v).json()
    assert costs["per_model"][0]["model_id"] == "claude-haiku-5-5" and float(costs["spend_today_usd"]) == 0.00015
    assert costs["per_agent"][0]["slug"] == "sage" and costs["org_daily_budget_usd"] == 20.0
    an = c.get("/api/v1/analytics?days=7", headers=v).json()
    assert len(an["per_agent"]) == 10 and an["runs"]["total"] == 0
    st = c.get("/api/v1/settings", headers=v).json()
    assert st["model_tiers"]["strong"] == "claude-opus-5-5"
    assert {m["email"]: m["role"] for m in st["members"]} == {"ceo@example.test": "owner", "viewer@example.test": "viewer"}
    wf = c.get("/api/v1/workflows", headers=v).json()
    assert len(wf["schedules"]) == 11 and wf["scheduler_running"] is False and wf["n8n_configured"] is False
    kb = c.get("/api/v1/knowledge?q=anything", headers=v).json()
    assert kb == {"documents": [], "company_memory": []}


async def test_agent_patch_validation(api):
    c = api["c"]
    ceo = h(token(CEO))
    assert c.patch("/api/v1/agents/nova", json={}, headers=ceo).status_code == 422
    assert c.patch("/api/v1/agents/nova", json={"daily_budget_usd": 50, "monthly_budget_usd": 10}, headers=ceo).status_code == 422
    assert c.patch("/api/v1/agents/nova", json={"status": "busy"}, headers=ceo).status_code == 422
    assert c.patch("/api/v1/agents/ghost", json={"status": "paused"}, headers=ceo).status_code == 404
    r = c.patch("/api/v1/agents/nova", json={"daily_budget_usd": 2.5}, headers=ceo).json()
    assert Decimal(str(r["daily_budget_usd"])) == Decimal("2.5")


async def test_events_stream_reports_changes_and_ends_with_token(api):
    c, pool, org = api["c"], api["pool"], api["org"]
    a = await ids(pool)
    tok = token(VIEWER, exp_in=5)

    def read_stream():
        return c.get("/api/v1/events", headers=h(tok)).text      # stream ends when the token expires

    reader = asyncio.create_task(asyncio.to_thread(read_stream))
    await asyncio.sleep(1.0)
    tid, _ = await TaskRepository(pool).create(NewTask(organization_id=org, agent_id=a["nova"], title="t", description="d"))
    body = await asyncio.wait_for(reader, 20)
    events = [json.loads(line[6:]) for line in body.splitlines() if line.startswith("data: ")]
    assert body.startswith("retry: 3000")
    assert {"kind": "task", "id": str(tid), "event": "created", "status": "QUEUED"}.items() <= events[0].items()


async def test_alerts_endpoint_lists_open_then_resolved_for_members_only(api):
    c, pool, org = api["c"], api["pool"], api["org"]
    await pool.execute(
        """INSERT INTO alerts (organization_id, key, severity, message) VALUES
             ($1, 'model.errors', 'warning', 'w'), ($1, 'runtime.circuit_open', 'critical', 'c')""", org)
    await pool.execute(
        "INSERT INTO alerts (organization_id, key, severity, message, resolved_at) VALUES ($1, 'tasks.failed', 'warning', 'r', now())", org)
    r = c.get("/api/v1/alerts", headers=h(token(VIEWER))).json()
    assert [a["key"] for a in r["open"]] == ["runtime.circuit_open", "model.errors"]
    assert [a["key"] for a in r["recent"]] == ["tasks.failed"]
    assert c.get("/api/v1/alerts", headers=h(token(OUTSIDER))).status_code == 403
    assert c.get("/api/v1/alerts").status_code == 401
