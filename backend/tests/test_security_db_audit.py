"""Phase 6 RLS / privilege audit, read from the catalog so a future migration cannot silently regress.

The test shim emulates Supabase's default privileges (API roles get ALL on new objects in `public`), so a
migration that forgets to enable RLS or revoke grants fails here.
"""
import json
import uuid

import asyncpg

# What the dashboard role may read. Everything else: no privilege at all.
AUTHENTICATED_READABLE = {
    "organizations", "users", "organization_members", "agents", "agent_channels", "agent_sessions", "tasks",
    "task_events", "agent_messages", "memories", "knowledge_documents", "approvals", "tool_permissions",
    "agent_runs", "model_usage", "audit_logs", "scheduled_jobs", "system_settings", "alerts",
}
WRITE_PRIVS = ("INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")


async def _conn(dsn):
    return await asyncpg.connect(dsn)


async def test_every_table_has_rls_and_no_unexpected_grants(migrated_db):
    conn = await _conn(migrated_db)
    try:
        tables = [r["relname"] for r in await conn.fetch(
            "SELECT relname FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relkind IN ('r','p')")]
        assert "budget_reservations" in tables
        no_rls = [r["relname"] for r in await conn.fetch(
            "SELECT relname FROM pg_class WHERE relnamespace='public'::regnamespace AND relkind IN ('r','p') "
            "AND NOT relrowsecurity")]
        assert no_rls == []
        problems = []
        for t in tables:
            for role in ("anon", "authenticated"):
                for priv in ("SELECT", *WRITE_PRIVS):
                    if await conn.fetchval("SELECT has_table_privilege($1, $2, $3)", role, f"public.{t}", priv):
                        if not (role == "authenticated" and priv == "SELECT" and t in AUTHENTICATED_READABLE):
                            problems.append((role, t, priv))
        assert problems == []
        # every readable table has a SELECT policy (otherwise the grant is pointless and suspicious)
        with_policy = {r["tablename"] for r in await conn.fetch(
            "SELECT tablename FROM pg_policies WHERE schemaname='public' AND cmd IN ('SELECT','ALL')")}
        assert AUTHENTICATED_READABLE <= with_policy
        # no write policies at all: dashboard writes go through the backend
        assert await conn.fetch("SELECT tablename, cmd FROM pg_policies WHERE schemaname='public' AND cmd <> 'SELECT'") == []
    finally:
        await conn.close()


async def test_policies_are_tenant_scoped(migrated_db):
    conn = await _conn(migrated_db)
    try:
        for r in await conn.fetch("SELECT tablename, policyname, roles, qual FROM pg_policies WHERE schemaname='public'"):
            assert set(r["roles"]) == {"authenticated"}, r["policyname"]
            q = r["qual"] or ""
            assert "is_org_member" in q or "has_org_role" in q or "auth.uid()" in q, (r["policyname"], q)
            assert q.strip().lower() not in ("true", "(true)"), r["policyname"]
    finally:
        await conn.close()


async def test_functions_sequences_and_views(migrated_db):
    conn = await _conn(migrated_db)
    try:
        callable_by_api = {r["proname"] for r in await conn.fetch(
            """SELECT p.proname FROM pg_proc p WHERE p.pronamespace = 'public'::regnamespace
               AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = p.oid AND d.deptype = 'e')  -- extension members
               AND (has_function_privilege('anon', p.oid, 'EXECUTE') OR has_function_privilege('authenticated', p.oid, 'EXECUTE'))""")}
        assert callable_by_api <= {"is_org_member", "has_org_role"}
        for sig in ("public.is_org_member(uuid)", "public.has_org_role(uuid, public.member_role[])"):
            assert not await conn.fetchval("SELECT has_function_privilege('anon', $1::regprocedure, 'EXECUTE')", sig)
        for r in await conn.fetch(
                "SELECT proname, proconfig FROM pg_proc WHERE pronamespace='public'::regnamespace AND prosecdef"):
            assert any(c.startswith("search_path=") for c in (r["proconfig"] or [])), r["proname"]
        seqs = await conn.fetch("SELECT relname FROM pg_class WHERE relnamespace='public'::regnamespace AND relkind='S'")
        for s in seqs:
            for role in ("anon", "authenticated"):
                assert not await conn.fetchval("SELECT has_sequence_privilege($1, $2, 'USAGE')", role, f"public.{s['relname']}")
        views = await conn.fetch(
            "SELECT relname, reloptions FROM pg_class WHERE relnamespace='public'::regnamespace AND relkind IN ('v','m')")
        for v in views:   # a view runs with its owner's rights unless security_invoker is set
            assert "security_invoker=true" in (v["reloptions"] or []), v["relname"]
    finally:
        await conn.close()


async def test_outsider_reads_nothing_of_another_tenant_on_any_table(migrated_db):
    """Generic cross-tenant check over every readable table that carries organization_id."""
    conn = await _conn(migrated_db)
    try:
        org_a = await conn.fetchval("SELECT id FROM organizations WHERE slug='prcuisa'")
        org_b = await conn.fetchval("INSERT INTO organizations (slug, name) VALUES ('other-co','Other') RETURNING id")
        ceo, outsider = uuid.uuid4(), uuid.uuid4()
        for uid, org, role in ((ceo, org_a, "owner"), (outsider, org_b, "owner")):
            await conn.execute("INSERT INTO auth.users (id, email) VALUES ($1, $2)", uid, f"{uid}@example.test")
            await conn.execute("INSERT INTO users (id, display_name) VALUES ($1, 'x')", uid)
            await conn.execute("INSERT INTO organization_members (organization_id, user_id, role) VALUES ($1,$2,$3)", org, uid, role)
        await conn.execute("INSERT INTO audit_logs (organization_id, actor_type, action, result) VALUES ($1,'system','t','success')", org_a)
        await conn.execute("INSERT INTO system_settings (organization_id, key, value) VALUES ($1, 'x.key', '1')", org_a)
        tables = [r["table_name"] for r in await conn.fetch(
            """SELECT table_name FROM information_schema.columns WHERE table_schema='public' AND column_name='organization_id'""")]
        tables = [t for t in tables if t in AUTHENTICATED_READABLE]
        seeded = {t: await conn.fetchval(f'SELECT count(*) FROM public."{t}" WHERE organization_id=$1', org_a) for t in tables}
        assert seeded["agents"] == 10 and seeded["tool_permissions"] > 0 and seeded["scheduled_jobs"] > 0
        await conn.execute("SET ROLE authenticated")
        await conn.execute("SELECT set_config('request.jwt.claims', $1, false)", json.dumps({"sub": str(outsider)}))
        leaks = {t: n for t in tables if (n := await conn.fetchval(f'SELECT count(*) FROM public."{t}" WHERE organization_id=$1', org_a))}
        assert leaks == {}
        await conn.execute("SELECT set_config('request.jwt.claims', $1, false)", json.dumps({"sub": str(ceo)}))
        visible = {t: await conn.fetchval(f'SELECT count(*) FROM public."{t}" WHERE organization_id=$1', org_a) for t in tables}
        assert visible == seeded            # and the member sees all of their own rows
        await conn.execute("SELECT set_config('request.jwt.claims', '', false)")
        assert sum([await conn.fetchval(f'SELECT count(*) FROM public."{t}"') for t in tables]) == 0   # no identity, no rows
    finally:
        await conn.close()
