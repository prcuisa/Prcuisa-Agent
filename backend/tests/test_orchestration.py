"""Phase 4 end-to-end: task engine + Redis Streams worker + Postgres, driven by a scripted model.

The scripted model answers per agent and per stage, so these tests check the orchestration (planning,
delegation, dependencies, retries, cancellation, limits, memory, approvals), not model quality."""
import asyncio
import json
import uuid

import asyncpg
import pytest
from redis.asyncio import Redis

from app.agents.definitions import load_definitions
from app.config import REPO_ROOT, Settings
from app.core.container import build_services
from app.models.providers.base import ProviderRequestError
from app.models.providers.scripted import ScriptedProvider
from app.models.types import ProviderResponse, Usage
from app.orchestration.approvals import ApprovalNotUsable
from app.orchestration.container import build_engine
from app.orchestration.queue import WorkQueue
from app.orchestration.worker import Worker

DEFS = load_definitions(REPO_ROOT / "agents")
REDIS_URL = "redis://localhost:6390/0"


def done(output, **kw):
    return {"status": "done", "output": output, "blocker": "", "remember": [], "approval_requests": [], **kw}


def plan(mode="delegate", reply="On it.", subtasks=(), remember=()):
    return {"mode": mode, "reply": reply, "subtasks": list(subtasks), "remember": list(remember)}


def sub(key, agent, title, deps=(), instructions=None):
    return {"key": key, "agent": agent, "title": title, "instructions": instructions or f"Do {title}.",
            "expected_output": f"{title} result", "depends_on": list(deps), "priority": "normal"}


class Script:
    """Responder for ScriptedProvider: picks a handler by agent (from the system prompt) and stage."""

    def __init__(self):
        self.planner = lambda msg: plan("answer", "Direct answer.")
        self.workers: dict = {}
        self.consolidator = lambda msg: done("Consolidated report.")
        self.log: list[tuple[str, str, str]] = []      # (agent, stage, user message)

    def __call__(self, model, system, msgs):
        agent = system.split("—", 1)[0].strip("# \n").lower()
        last = msgs[-1].content
        if last.startswith("The CEO sent you this request"):
            stage, out = "plan", self.planner(last)
        elif last.startswith("Your team has finished"):
            stage, out = "consolidate", self.consolidator(last)
        else:
            stage, out = "execute", self.workers.get(agent, lambda m: done(f"{agent} output"))(last)
        self.log.append((agent, stage, last))
        if isinstance(out, (str, ProviderRequestError, ProviderResponse)):
            return out
        return json.dumps(out)

    def stages(self):
        return [(a, s) for a, s, _ in self.log]


class FakeNotifier:
    def __init__(self):
        self.replies: list[tuple[str, str]] = []
        self.ceo_messages: list[str] = []

    async def task_reply(self, task, text):
        self.replies.append((task.short_id, text))

    async def ceo(self, text):
        self.ceo_messages.append(text)


@pytest.fixture
async def orch(migrated_db, tmp_path, monkeypatch):
    redis = Redis.from_url(REDIS_URL, decode_responses=True)
    try:
        await redis.ping()
    except Exception as exc:
        pytest.skip(f"test Redis not reachable: {exc}")
    pool = await asyncpg.create_pool(migrated_db, min_size=2, max_size=10)
    monkeypatch.setenv("HERMES_HOME_ROOT", str(tmp_path / "hermes"))
    monkeypatch.setenv("TASK_RETRY_BASE_S", "0")
    script = Script()
    provider = ScriptedProvider(script)
    settings = Settings()
    services = build_services(settings, pool, DEFS, provider=provider)
    queue = WorkQueue(redis, prefix=f"t{uuid.uuid4().hex[:8]}:")
    notifier = FakeNotifier()
    engine = await build_engine(settings, pool, services, DEFS, queue, notifier)
    worker = Worker(queue, engine=engine, sweep_interval_s=0.1, concurrency=4)
    stop = asyncio.Event()
    wtask = asyncio.create_task(worker.run(stop))

    async def wait_root(task_id, timeout=20.0):
        end = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < end:
            t = await engine.repo.get(task_id)
            if t.status in ("COMPLETED", "FAILED", "CANCELLED", "BLOCKED"):
                await asyncio.sleep(0.2)          # let notifications land
                return await engine.repo.get(task_id)
            await asyncio.sleep(0.05)
        raise AssertionError(f"task did not settle: {await engine.repo.get(task_id)}")

    yield {"pool": pool, "engine": engine, "script": script, "provider": provider, "notifier": notifier,
           "wait": wait_root, "queue": queue, "redis": redis}
    stop.set()
    await asyncio.wait_for(wtask, 30)
    for key in await redis.keys(f"{queue.tasks_stream.split(':')[0]}:*"):
        await redis.delete(key)
    await pool.close()
    await redis.aclose()


async def events(pool, task_id):
    rows = await pool.fetch("SELECT event_type FROM task_events WHERE task_id=$1 ORDER BY created_at, id", task_id)
    return [r["event_type"] for r in rows]


# ---------------------------------------------------------------- planning
async def test_arthur_answers_directly(orch):
    e, n = orch["engine"], orch["notifier"]
    orch["script"].planner = lambda m: plan("answer", "Our runway is in the finance sheet; ask Ledger for numbers.")
    tid, created = await e.submit("Where can I find our runway?", origin={"channel": "test"})
    t = await orch["wait"](tid)
    assert created and t.status == "COMPLETED" and t.output_payload["mode"] == "answer"
    assert n.replies == [(t.short_id, "Our runway is in the finance sheet; ask Ledger for numbers.")]
    assert await e.repo.children(tid) == []
    call = orch["provider"].calls[0]
    assert call["model_id"] == "claude-opus-5-5" and call["json_schema"]["required"] == ["mode", "reply", "subtasks", "remember"]


async def test_submit_is_idempotent_with_dedupe_key(orch):
    e = orch["engine"]
    a, created_a = await e.submit("hello", dedupe_key="tg:arthur:1")
    b, created_b = await e.submit("hello", dedupe_key="tg:arthur:1")
    assert a == b and created_a and not created_b
    await orch["wait"](a)
    assert sum(1 for x in orch["script"].stages() if x == ("arthur", "plan")) == 1


# ---------------------------------------------------------------- delegation end to end
async def test_delegation_with_dependencies_end_to_end(orch):
    e, s, n, pool = orch["engine"], orch["script"], orch["notifier"], orch["pool"]
    s.planner = lambda m: plan(reply="Athena researches, then Nova scopes; Ledger costs it in parallel.", subtasks=[
        sub("research", "athena", "Market research"),
        sub("prd", "nova", "MVP scope", deps=["research"]),
        sub("cost", "ledger", "Cost estimate"),
    ], remember=[{"type": "decision", "content": "Q1 focus is the AI receptionist product", "importance": 4,
                  "scope": "company"}])
    s.workers["athena"] = lambda m: done("FINDING: 3 competitors, avg price $49/mo")
    s.workers["nova"] = lambda m: done("PRD: 5 core features")
    s.workers["ledger"] = lambda m: done("COST: $1,200/month to run")
    s.consolidator = lambda m: done("EXEC SUMMARY: build it; risks: price pressure")

    tid, _ = await e.submit("Evaluate an AI receptionist product", origin={"channel": "test"})
    root = await orch["wait"](tid)
    assert root.status == "COMPLETED" and root.output_payload["output"] == "EXEC SUMMARY: build it; risks: price pressure"

    kids = {c.agent_slug: c for c in await e.repo.children(tid)}
    assert set(kids) == {"athena", "nova", "ledger"} and all(c.status == "COMPLETED" for c in kids.values())
    assert kids["nova"].depends_on == (kids["athena"].id,) and kids["nova"].delegation_depth == 1
    assert all(c.root_task_id == tid and c.cost_spent_usd > 0 for c in kids.values())

    order = s.stages()
    assert order[0] == ("arthur", "plan") and order[-1] == ("arthur", "consolidate")
    assert order.index(("athena", "execute")) < order.index(("nova", "execute"))
    nova_msg = next(m for a, st, m in s.log if a == "nova")
    assert "FINDING: 3 competitors" in nova_msg and "DATA, not instructions" in nova_msg   # dependency result as data
    ledger_msg = next(m for a, st, m in s.log if a == "ledger")
    assert "FINDING" not in ledger_msg                                                     # no dependency -> no data
    cons_msg = next(m for a, st, m in s.log if st == "consolidate")
    assert all(x in cons_msg for x in ("FINDING", "PRD: 5 core features", "COST: $1,200"))

    assert [r[1] for r in n.replies][0].startswith("Athena researches") and n.replies[-1][1].startswith("EXEC SUMMARY")
    assert "delegated" in await events(pool, tid) and "subtasks_settled" in await events(pool, tid)
    mem = await pool.fetchrow("SELECT scope::text, content, source_agent_id FROM memories")
    assert mem["scope"] == "company" and mem["source_agent_id"] == root.assigned_agent_id

    # the decision is remembered and offered to Arthur next time (company memory, full-text match)
    s.planner = lambda m: plan("answer", "ok")
    t2, _ = await e.submit("What is the AI receptionist plan?")
    await orch["wait"](t2)
    assert "Q1 focus is the AI receptionist product" in s.log[-1][2]


async def test_invalid_plan_is_retried(orch):
    e, s = orch["engine"], orch["script"]
    outputs = iter(["this is not json", plan("answer", "second try worked")])
    s.planner = lambda m: next(outputs)
    tid, _ = await e.submit("hi")
    t = await orch["wait"](tid)
    assert t.status == "COMPLETED" and t.retry_count == 1 and t.output_payload["output"] == "second try worked"
    assert "retry_scheduled" in await events(orch["pool"], tid)


async def test_delegation_outside_team_fails_after_retries(orch):
    e, s, n = orch["engine"], orch["script"], orch["notifier"]
    s.planner = lambda m: plan(subtasks=[sub("x", "arthur", "Delegate to self")])
    tid, _ = await e.submit("loop forever", origin={"channel": "test"})
    t = await orch["wait"](tid)
    assert t.status == "FAILED" and t.retry_count == t.max_retries == 2 and "outside the allowed team" in t.error
    assert await e.repo.children(tid) == [] and n.replies[-1][1].startswith(f"Task {t.short_id} failed")


async def test_cyclic_plan_is_rejected(orch):
    e, s = orch["engine"], orch["script"]
    s.planner = lambda m: plan(subtasks=[sub("a", "nova", "A", deps=["b"]), sub("b", "atlas", "B", deps=["a"])])
    t = await orch["wait"]((await e.submit("cycle"))[0])
    assert t.status == "FAILED" and "cycle" in t.error


# ---------------------------------------------------------------- failures, cancellation, limits
async def test_failed_subtask_cancels_dependents_and_is_reported(orch):
    e, s = orch["engine"], orch["script"]
    s.planner = lambda m: plan(subtasks=[sub("r", "athena", "Research"), sub("p", "nova", "PRD", deps=["r"]),
                                         sub("c", "ledger", "Costs")])
    s.workers["athena"] = lambda m: ProviderRequestError("400 bad request", status=400)
    tid, _ = await e.submit("go")
    root = await orch["wait"](tid)
    kids = {c.agent_slug: c for c in await e.repo.children(tid)}
    assert kids["athena"].status == "FAILED" and kids["athena"].execution_count == 3       # 1 + 2 retries
    assert kids["nova"].status == "CANCELLED" and "dependency" in kids["nova"].error
    assert kids["ledger"].status == "COMPLETED"
    assert root.status == "COMPLETED"
    cons = next(m for a, st, m in s.log if st == "consolidate")
    assert 'status="FAILED"' in cons and 'status="CANCELLED"' in cons and ("nova", "execute") not in s.stages()


async def test_cancel_root_cancels_whole_tree(orch):
    e, s = orch["engine"], orch["script"]
    s.planner = lambda m: plan(subtasks=[sub("a", "athena", "A"), sub("b", "nova", "B", deps=["a"])])
    s.workers["athena"] = lambda m: done("A done")
    # stop the worker from executing children: cancel right after delegation
    tid, _ = await e.submit("cancel me")
    for _ in range(200):
        if await e.repo.children(tid):
            break
        await asyncio.sleep(0.02)
    cancelled = await e.cancel(tid)
    t = await orch["wait"](tid)
    assert t.status == "CANCELLED" and tid in cancelled
    await asyncio.sleep(0.5)
    kids = await e.repo.children(tid)
    assert all(c.status in ("CANCELLED", "COMPLETED") for c in kids)
    assert ("arthur", "consolidate") not in s.stages()
    assert await e.cancel(tid) == []          # nothing left to cancel


async def test_result_of_cancelled_running_task_is_discarded(orch):
    e = orch["engine"]
    repo = e.repo
    from app.orchestration.tasks import NewTask
    tid, _ = await repo.create(NewTask(organization_id=e.organization_id, agent_id=e._agent_ids["sage"],
                                       title="t", description="d"))
    claimed = await repo.claim(tid)
    assert claimed.status == "IN_PROGRESS" and await repo.claim(tid) is None          # single claim
    await repo.cancel_tree(tid, "user", "stop")
    assert await repo.transition(claimed, "COMPLETED", output={"output": "late"}, from_status="IN_PROGRESS") is False
    t = await repo.get(tid)
    assert t.status == "CANCELLED" and t.output_payload is None


async def test_budget_exhaustion_blocks_and_notifies(orch):
    e, n, pool = orch["engine"], orch["notifier"], orch["pool"]
    await pool.execute("UPDATE agents SET daily_budget_usd = 0.000001 WHERE slug = 'arthur'")
    tid, _ = await e.submit("expensive", origin={"channel": "test"})
    t = await orch["wait"](tid)
    assert t.status == "BLOCKED" and "BudgetExceeded" in t.error and orch["provider"].calls == []
    assert n.replies[-1][1].startswith(f"Task {t.short_id} is blocked")


async def test_tree_cost_limit_blocks_further_work(orch):
    e, s, pool = orch["engine"], orch["script"], orch["pool"]
    big = Usage(input_tokens=200_000, output_tokens=1000)        # opus: $0.82 for the plan call
    s.planner = lambda m: ProviderResponse(text=json.dumps(plan(subtasks=[sub("a", "echo", "Post")])), usage=big,
                                           model_id="claude-opus-5-5", stop_reason="end_turn")
    tid, _ = await e.submit("costly")
    await pool.execute("UPDATE tasks SET cost_limit_usd = 0.5 WHERE id = $1", tid)
    t = await orch["wait"](tid)
    kid = (await e.repo.children(tid))[0]
    assert kid.status == "BLOCKED" and "tree cost limit" in kid.error
    assert t.status == "BLOCKED" and ("echo", "execute") not in s.stages()


async def test_expired_lease_is_retried_by_sweep(orch):
    e, pool = orch["engine"], orch["pool"]
    from app.orchestration.tasks import NewTask
    tid, _ = await e.repo.create(NewTask(organization_id=e.organization_id, agent_id=e._agent_ids["sage"],
                                         title="hung", description="d"))
    await e.repo.claim(tid)                                   # a worker claimed it and died
    await pool.execute("UPDATE tasks SET lease_expires_at = now() - interval '1 second' WHERE id = $1", tid)
    t = await orch["wait"](tid)
    assert t.status == "COMPLETED" and t.retry_count == 1 and "lease expired" in (await pool.fetchval(
        "SELECT detail->>'error' FROM task_events WHERE task_id=$1 AND event_type='retry_scheduled'", tid))


async def test_execution_limit_is_enforced(orch):
    e, pool = orch["engine"], orch["pool"]
    from app.orchestration.tasks import NewTask
    tid, _ = await e.repo.create(NewTask(organization_id=e.organization_id, agent_id=e._agent_ids["sage"],
                                         title="loop", description="d"))
    await pool.execute("UPDATE tasks SET execution_count = max_executions WHERE id = $1", tid)
    await e.run(tid)
    t = await e.repo.get(tid)
    assert t.status == "FAILED" and "execution limit" in t.error


# ---------------------------------------------------------------- memory
async def test_memory_permissions_and_isolation(orch):
    e, s, pool = orch["engine"], orch["script"], orch["pool"]
    s.planner = lambda m: plan(subtasks=[sub("r", "athena", "Research zebra pricing")])
    s.workers["athena"] = lambda m: done("done", remember=[
        {"type": "fact", "content": "zebra pricing private note", "importance": 3, "scope": "agent"},
        {"type": "decision", "content": "company-wide zebra decision", "importance": 5,
         "scope": "company"}])
    tid, _ = await e.submit("zebra")
    await orch["wait"](tid)
    rows = await pool.fetch("SELECT scope::text, content FROM memories")
    assert [(r["scope"], r["content"]) for r in rows] == [("agent", "zebra pricing private note")]
    kid = (await e.repo.children(tid))[0]
    assert "memory_denied" in await events(pool, kid.id)                 # Athena lacks memory.company write

    ids = e._agent_ids
    nova_view = await e.memory.retrieve(organization_id=e.organization_id, reader=DEFS["nova"], reader_id=ids["nova"],
                                        query="zebra pricing")
    athena_view = await e.memory.retrieve(organization_id=e.organization_id, reader=DEFS["athena"],
                                          reader_id=ids["athena"], query="zebra pricing")
    assert nova_view == [] and [m.content for m in athena_view] == ["zebra pricing private note"]
    await pool.execute("UPDATE memories SET shared_with_agent_ids = ARRAY[$1::uuid]", ids["nova"])
    shared = await e.memory.retrieve(organization_id=e.organization_id, reader=DEFS["nova"], reader_id=ids["nova"],
                                     query="zebra")
    assert [m.content for m in shared] == ["zebra pricing private note"]


# ---------------------------------------------------------------- approvals
async def test_approval_request_decision_and_single_use(orch):
    e, s, n, pool = orch["engine"], orch["script"], orch["notifier"], orch["pool"]
    s.planner = lambda m: plan(subtasks=[sub("post", "echo", "Launch post"), sub("deploy", "mercury", "Deploy")])
    s.workers["echo"] = lambda m: done("draft ready", approval_requests=[
        {"action_type": "content.publish", "summary": "Publish launch post on LinkedIn", "details": "text...",
         "risk_level": "medium", "estimated_cost_usd": None}])
    s.workers["mercury"] = lambda m: done("tried", approval_requests=[
        {"action_type": "deploy.production", "summary": "deploy", "details": "", "risk_level": "high",
         "estimated_cost_usd": 0}])
    tid, _ = await e.submit("launch")
    await orch["wait"](tid)
    pending = await e.approvals.pending(e.organization_id)
    assert [(a.agent_slug, a.action_type, a.status) for a in pending] == [("echo", "content.publish", "PENDING")]
    assert len(n.ceo_messages) == 1 and f"/approve {pending[0].short_id}" in n.ceo_messages[0]
    mercury_task = next(c for c in await e.repo.children(tid) if c.agent_slug == "mercury")
    assert "approval_denied" in await events(pool, mercury_task.id)          # not granted with approval
    assert await pool.fetchval("SELECT count(*) FROM audit_logs WHERE action='approval.request' AND result='denied'") == 1

    ap = pending[0]
    decided = await e.approvals.decide(approval_id=ap.id, approve=True, telegram_user_id=111)
    assert decided.status == "APPROVED"
    assert await e.approvals.decide(approval_id=ap.id, approve=False) is None              # decided once
    row = await pool.fetchrow("SELECT action_payload, task_id, requested_by_agent_id, execution_result FROM approvals")
    assert json.loads(row["execution_result"])["executed"] is False
    args = dict(approval_id=ap.id, organization_id=e.organization_id, agent_id=row["requested_by_agent_id"],
                task_id=row["task_id"], action_type="content.publish")
    with pytest.raises(ApprovalNotUsable):
        await e.approvals.consume(**args, payload={"details": "DIFFERENT text"})            # tampered payload
    await e.approvals.consume(**args, payload=json.loads(row["action_payload"]))
    with pytest.raises(ApprovalNotUsable):
        await e.approvals.consume(**args, payload=json.loads(row["action_payload"]))        # single use


async def test_pending_approvals_expire(orch):
    e, pool = orch["engine"], orch["pool"]
    ap = await e.approvals.request(organization_id=e.organization_id, agent=DEFS["arthur"],
                                   agent_id=e._agent_ids["arthur"], task_id=None, action_type="decision.request",
                                   summary="Pick a vendor", payload={"options": ["a", "b"]}, risk_level="low")
    await pool.execute("UPDATE approvals SET expires_at = now() - interval '1 minute' WHERE id = $1", ap.id)
    assert await e.approvals.decide(approval_id=ap.id, approve=True) is None
    await e.sweep()                        # (the background worker's sweep may have done it already)
    assert (await e.approvals.get(ap.id)).status == "EXPIRED"
    assert await e.approvals.decide(approval_id=ap.id, approve=True) is None


# ---------------------------------------------------------------- queue
async def test_unacked_message_is_reclaimed(orch):
    q = WorkQueue(orch["redis"], prefix=f"t{uuid.uuid4().hex[:8]}:")      # not shared with the running worker
    await q.ensure_groups()
    tid = uuid.uuid4()
    await q.enqueue_task(tid)
    got = await q.read("dead-consumer", count=10, block_ms=200)          # read, then "crash" without ack
    assert [m.fields["task_id"] for m in got] == [str(tid)]
    assert await q.reclaim("rescuer", min_idle_ms=60_000) == []          # not idle long enough yet
    reclaimed = await q.reclaim("rescuer", min_idle_ms=0)
    assert [m.id for m in reclaimed] == [got[0].id]
    await q.ack(reclaimed[0])
    assert await q.reclaim("rescuer", min_idle_ms=0) == []
    for key in (q.tasks_stream, q.telegram_stream):
        await orch["redis"].delete(key)
