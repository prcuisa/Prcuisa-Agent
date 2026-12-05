"""The brief's critical end-to-end scenario (section 18), run on test credentials and test data.

CEO -> Arthur (Telegram webhook) -> Redis -> worker -> engine -> Athena research -> Nova PRD (uses the research)
-> Ledger feasibility + Pixel quality/risk (both use the PRD) -> Arthur consolidates -> final proposal to the CEO.
Then the dashboard API's task view shows the whole history, and the audit log holds every action.

The model is scripted (no API key is used or needed), so this verifies OUR orchestration end to end, not Claude's
answers. The same flow against the real API is `app.cli.live_check` once a key exists.
"""
import asyncio
import time

from app.repositories.dashboard import DashboardRepository
from tests.test_orchestration import done, plan, sub
from tests.test_orchestration_telegram import stack, upd  # noqa: F401

REQUEST = "Research an AI SaaS opportunity for Indonesian SMEs and prepare an MVP proposal."


async def test_ceo_request_to_final_proposal(stack):  # noqa: F811
    s = stack["script"]
    s.planner = lambda m: plan(reply="Athena researches first; Nova, Ledger and Pixel follow.", subtasks=[
        sub("research", "athena", "Market research: AI SaaS for Indonesian SMEs"),
        sub("prd", "nova", "MVP product requirements", deps=["research"]),
        sub("finance", "ledger", "Business feasibility", deps=["prd"]),
        sub("quality", "pixel", "Quality and risk requirements", deps=["prd"]),
    ])
    s.workers["athena"] = lambda m: done("RESEARCH: 64M SMEs; invoicing + WhatsApp CRM is underserved.")
    s.workers["nova"] = lambda m: done("PRD: WhatsApp-first invoicing assistant." if "RESEARCH:" in m
                                       else "PRD WITHOUT RESEARCH")
    s.workers["ledger"] = lambda m: done("FINANCE: break-even at 900 paying SMEs." if "PRD:" in m else "NO PRD")
    s.workers["pixel"] = lambda m: done("QUALITY: PDP-law data handling, 99.5% uptime." if "PRD:" in m else "NO PRD")
    s.consolidator = lambda m: done("PROPOSAL: build the WhatsApp invoicing MVP; feasible; risks covered."
                                    if all(k in m for k in ("RESEARCH:", "PRD:", "FINANCE:", "QUALITY:")) else "INCOMPLETE")

    # 1. Arthur receives the CEO's message through his bot.
    await stack["post"](upd(9001, REQUEST))
    end = time.time() + 30
    while time.time() < end and not any(t.startswith("PROPOSAL") for t in [m["text"] for m in stack["fake"].sent()]):
        await asyncio.sleep(0.05)
    texts = [m["text"] for m in stack["fake"].sent()]
    # 10. Arthur delivers the final proposal to the CEO (after an acknowledgement).
    assert texts[0].startswith("Athena researches first")
    assert any(t.startswith("PROPOSAL: build the WhatsApp invoicing MVP") for t in texts), texts
    assert all(m["chat_id"] == 111111 for m in stack["fake"].sent())

    # 3-9. Delegation order and data flow (each step saw its inputs, checked by the scripted handlers above).
    order = [a for a, st in s.stages() if st == "execute"]
    assert order[0] == "athena" and order[1] == "nova" and set(order[2:]) == {"ledger", "pixel"}
    assert s.stages()[0] == ("arthur", "plan") and s.stages()[-1] == ("arthur", "consolidate")

    # 2. A master task exists; 11. the dashboard shows the complete history.
    eng, pool = stack["engine"], stack["pool"]
    root = (await eng.repo.recent_roots(eng.organization_id, 1))[0]
    detail = await DashboardRepository(pool).task_detail(eng.organization_id, root.id)
    assert detail["status"] == "COMPLETED" and detail["agent_slug"] == "arthur" and detail["channel"] == "telegram"
    assert "PROPOSAL" in str(detail["output_payload"])
    kids = {c["agent_slug"]: c for c in detail["children"]}
    assert set(kids) == {"athena", "nova", "ledger", "pixel"} and all(c["status"] == "COMPLETED" for c in kids.values())
    assert kids["nova"]["depends_on"] == [kids["athena"]["id"]]
    assert kids["ledger"]["depends_on"] == kids["pixel"]["depends_on"] == [kids["nova"]["id"]]
    events = [e["to_status"] for e in detail["events"] if e["to_status"]]
    assert events[0] in ("QUEUED", "ASSIGNED") and events[-1] == "COMPLETED"

    # 12. Every action is in the audit log, attributed to the right agent.
    rows = await pool.fetch(
        """SELECT l.action, l.result, a.slug FROM audit_logs l LEFT JOIN agents a ON a.id = l.agent_id
           WHERE l.organization_id = $1 AND l.created_at >= $2""", eng.organization_id, root.created_at)
    got = {(r["action"], r["slug"]) for r in rows}
    assert {("task.create", "arthur"), ("task.delegate", "arthur")} <= got
    assert {("agent.run", slug) for slug in ("arthur", "athena", "nova", "ledger", "pixel")} <= got
    assert all(r["result"] == "success" for r in rows if r["action"] in ("task.create", "task.delegate", "agent.run"))
    # Cost accounting: every model call was recorded against the task tree.
    usage = await pool.fetchval("SELECT count(*) FROM model_usage WHERE task_id = ANY($1::uuid[])",
                                [root.id, *[c["id"] for c in kids.values()]])
    assert usage >= 6      # plan + 4 specialists + consolidation
