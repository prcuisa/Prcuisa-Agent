"""Row Level Security verified with real role switching against the real migrations."""
import json
import uuid

import asyncpg
import pytest


async def _setup_two_orgs(conn):
    org_a = await conn.fetchval("SELECT id FROM organizations WHERE slug = 'prcuisa'")
    org_b = await conn.fetchval("INSERT INTO organizations (slug, name) VALUES ('other-co', 'Other') RETURNING id")
    users = {}
    for label, org, role in (("ceo", org_a, "owner"), ("viewer", org_a, "viewer"), ("outsider", org_b, "owner")):
        uid = uuid.uuid4()
        await conn.execute("INSERT INTO auth.users (id, email) VALUES ($1, $2)", uid, f"{label}@example.test")
        await conn.execute("INSERT INTO users (id, display_name) VALUES ($1, $2)", uid, label)
        await conn.execute("INSERT INTO organization_members (organization_id, user_id, role) VALUES ($1,$2,$3)",
                           org, uid, role)
        users[label] = uid
    agent_b = await conn.fetchval(
        "INSERT INTO agents (organization_id, code, slug, name, position) VALUES ($1,'AG01','arthur','B','x') RETURNING id",
        org_b)
    await conn.execute("INSERT INTO audit_logs (organization_id, actor_type, action, result) VALUES ($1,'system','test','success')", org_a)
    await conn.execute("INSERT INTO tasks (organization_id, created_by_type, title, assigned_agent_id) VALUES ($1,'user','B task',$2)", org_b, agent_b)
    return org_a, org_b, users


async def _as(conn, role: str, user_id=None):
    await conn.execute(f"SET ROLE {role}")
    claims = json.dumps({"sub": str(user_id), "role": role}) if user_id else ""
    await conn.execute("SELECT set_config('request.jwt.claims', $1, false)", claims)


async def test_member_sees_only_own_organization(migrated_db):
    conn = await asyncpg.connect(migrated_db)
    try:
        org_a, org_b, users = await _setup_two_orgs(conn)
        await _as(conn, "authenticated", users["ceo"])
        assert await conn.fetchval("SELECT count(*) FROM agents") == 10
        assert await conn.fetchval("SELECT count(*) FROM agents WHERE organization_id = $1", org_b) == 0
        assert await conn.fetchval("SELECT count(*) FROM tasks") == 0
        assert {r["slug"] for r in await conn.fetch("SELECT slug FROM organizations")} == {"prcuisa"}

        await conn.execute("RESET ROLE")
        await _as(conn, "authenticated", users["outsider"])
        assert await conn.fetchval("SELECT count(*) FROM agents") == 1
        assert await conn.fetchval("SELECT count(*) FROM tasks") == 1
    finally:
        await conn.close()


async def test_anon_sees_nothing(migrated_db):
    conn = await asyncpg.connect(migrated_db)
    try:
        await _as(conn, "anon")
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await conn.fetch("SELECT * FROM agents")
    finally:
        await conn.close()


async def test_authenticated_cannot_write_directly(migrated_db):
    conn = await asyncpg.connect(migrated_db)
    try:
        org_a, _, users = await _setup_two_orgs(conn)
        await _as(conn, "authenticated", users["ceo"])
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await conn.execute("UPDATE agents SET status = 'paused'")
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await conn.execute("INSERT INTO approvals (organization_id) VALUES ($1)", org_a)
    finally:
        await conn.close()


async def test_audit_logs_and_settings_are_admin_only(migrated_db):
    conn = await asyncpg.connect(migrated_db)
    try:
        _, _, users = await _setup_two_orgs(conn)
        await _as(conn, "authenticated", users["viewer"])
        assert await conn.fetchval("SELECT count(*) FROM audit_logs") == 0
        await conn.execute("RESET ROLE")
        await _as(conn, "authenticated", users["ceo"])
        assert await conn.fetchval("SELECT count(*) FROM audit_logs") == 1
    finally:
        await conn.close()


async def test_backend_internal_tables_not_exposed(migrated_db):
    conn = await asyncpg.connect(migrated_db)
    try:
        _, _, users = await _setup_two_orgs(conn)
        await _as(conn, "authenticated", users["ceo"])
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await conn.fetch("SELECT * FROM telegram_updates")
    finally:
        await conn.close()


async def test_every_public_table_has_rls(migrated_db):
    conn = await asyncpg.connect(migrated_db)
    try:
        off = await conn.fetch("SELECT tablename FROM pg_tables WHERE schemaname='public' AND NOT rowsecurity")
        assert off == []
    finally:
        await conn.close()


async def test_audit_log_is_append_only(migrated_db):
    conn = await asyncpg.connect(migrated_db)
    try:
        org = await conn.fetchval("SELECT id FROM organizations WHERE slug='prcuisa'")
        await conn.execute("INSERT INTO audit_logs (organization_id, actor_type, action, result) VALUES ($1,'system','x','success')", org)
        with pytest.raises(asyncpg.RaiseError, match="append-only"):
            await conn.execute("UPDATE audit_logs SET action = 'tampered'")
        with pytest.raises(asyncpg.RaiseError, match="append-only"):
            await conn.execute("DELETE FROM audit_logs")
    finally:
        await conn.close()


async def test_cross_tenant_reference_rejected(migrated_db):
    """A task in org A cannot be assigned to an agent that belongs to org B (composite FK)."""
    conn = await asyncpg.connect(migrated_db)
    try:
        org_a, org_b, _ = await _setup_two_orgs(conn)
        agent_b = await conn.fetchval("SELECT id FROM agents WHERE organization_id = $1", org_b)
        with pytest.raises(asyncpg.ForeignKeyViolationError):
            await conn.execute("INSERT INTO tasks (organization_id, created_by_type, title, assigned_agent_id) VALUES ($1,'user','x',$2)", org_a, agent_b)
    finally:
        await conn.close()


async def test_delegation_depth_limit_enforced_by_db(migrated_db):
    conn = await asyncpg.connect(migrated_db)
    try:
        org = await conn.fetchval("SELECT id FROM organizations WHERE slug='prcuisa'")
        with pytest.raises(asyncpg.CheckViolationError):
            await conn.execute("INSERT INTO tasks (organization_id, created_by_type, title, delegation_depth) VALUES ($1,'user','x',6)", org)
    finally:
        await conn.close()
