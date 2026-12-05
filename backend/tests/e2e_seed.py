"""Build the database for the dashboard's Playwright tests: a fresh local database from the real migrations,
the E2E identities from dashboard/e2e/users.json, and a few clearly labelled fixture rows.

Usage: uv run python tests/e2e_seed.py <admin-dsn> <database-name>
Refuses anything but a loopback/socket server and a database named prcuisa_e2e*. Test data only.
"""
import asyncio
import json
import sys
from urllib.parse import urlparse

import asyncpg

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
from app.agents.definitions import load_definitions  # noqa: E402
from app.config import REPO_ROOT  # noqa: E402
from app.orchestration.approvals import ApprovalService  # noqa: E402
from app.orchestration.tasks import NewTask, TaskRepository  # noqa: E402
from tests.conftest import MIGRATION_FILES  # noqa: E402

USERS = json.loads((REPO_ROOT / "dashboard/e2e/users.json").read_text())["users"]


async def main(admin_dsn: str, name: str) -> None:
    host = urlparse(admin_dsn).hostname or ""
    if not name.startswith("prcuisa_e2e") or not (host in ("localhost", "127.0.0.1") or "host=/" in admin_dsn):
        raise SystemExit("refusing: e2e seeding only runs against a local server and a prcuisa_e2e* database")
    admin = await asyncpg.connect(admin_dsn)
    await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
    await admin.execute(f'CREATE DATABASE "{name}"')
    await admin.close()
    dsn = admin_dsn.replace("/postgres?", f"/{name}?")
    conn = await asyncpg.connect(dsn)
    for f in MIGRATION_FILES:
        await conn.execute(f.read_text(encoding="utf-8"))
    await conn.close()

    pool = await asyncpg.create_pool(dsn, min_size=1, max_size=2)
    org = await pool.fetchval("SELECT id FROM organizations WHERE slug='prcuisa'")
    for u in USERS:
        await pool.execute("INSERT INTO auth.users (id, email) VALUES ($1, $2)", u["id"], u["email"])
        await pool.execute("INSERT INTO users (id, display_name) VALUES ($1, $2)", u["id"], u["email"].split("@")[0])
        await pool.execute("INSERT INTO organization_members (organization_id, user_id, role) VALUES ($1, $2, $3)",
                           org, u["id"], u["role"])
    a = {r["slug"]: r["id"] for r in await pool.fetch("SELECT slug, id FROM agents")}
    repo = TaskRepository(pool)
    root, _ = await repo.create(NewTask(organization_id=org, agent_id=a["arthur"], title="E2E fixture: launch plan",
                                        description="Fixture task for dashboard tests.", stage="plan"))
    kid, _ = await repo.create(NewTask(organization_id=org, agent_id=a["echo"], title="E2E fixture: draft post",
                                       description="Fixture subtask.", parent_task_id=root, root_task_id=root,
                                       delegation_depth=1, created_by_type="agent", created_by_agent_id=a["arthur"]))
    failed, _ = await repo.create(NewTask(organization_id=org, agent_id=a["nova"], title="E2E fixture: failed report",
                                          description="Fixture task that failed."))
    await pool.execute("UPDATE tasks SET status='FAILED', error='fixture failure' WHERE id=$1", failed)
    running, _ = await repo.create(NewTask(organization_id=org, agent_id=a["athena"], title="E2E fixture: running research",
                                           description="Fixture task in progress."))
    await pool.execute("UPDATE tasks SET status='IN_PROGRESS', started_at=now() WHERE id=$1", running)
    await pool.execute("INSERT INTO alerts (organization_id, key, severity, message) VALUES "
                       "($1, 'queue.stalled', 'warning', 'E2E fixture alert: a task is waiting in the queue')", org)
    await ApprovalService(pool).request(
        organization_id=org, agent=load_definitions(REPO_ROOT / "agents")["echo"], agent_id=a["echo"], task_id=kid,
        action_type="content.publish", summary="E2E fixture: publish post", payload={"details": "fixture"},
        risk_level="medium")
    sid = await pool.fetchval("""INSERT INTO agent_sessions (organization_id, agent_id, external_chat_id)
                                 VALUES ($1, $2, 'e2e-chat') RETURNING id""", org, a["sage"])
    await pool.execute("""INSERT INTO agent_messages (organization_id, agent_id, session_id, role, content, created_at)
                          VALUES ($1,$2,$3,'user','E2E fixture question', now() - interval '1 minute'),
                                 ($1,$2,$3,'assistant','E2E fixture answer', now())""",
                       org, a["sage"], sid)
    await pool.execute(
        """INSERT INTO model_usage (organization_id, agent_id, provider, model_id, tier, input_tokens, output_tokens,
             estimated_cost_usd, success) VALUES ($1,$2,'anthropic','claude-haiku-5-5','lightweight',1000,100,0.0015,true)""",
        org, a["sage"])
    await pool.close()
    print(f"seeded {name}")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2]))
