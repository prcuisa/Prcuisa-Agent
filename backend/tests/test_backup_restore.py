"""Phase 6 backup/restore: infra/scripts/backup.sh + restore.sh against real Postgres.

The restore is verified three ways: the scripts' own manifest check, a content checksum of every table
(source vs restored), and the security posture (RLS, policies, grants) surviving the round trip."""
import os
import shutil
import subprocess
import uuid

import asyncpg
import pytest

from tests.conftest import ADMIN_DSN, MIGRATION_FILES, REPO

SCRIPTS = REPO / "infra/scripts"
pytestmark = pytest.mark.skipif(shutil.which("pg_dump") is None, reason="pg_dump not installed")


def run(script, *args, env):
    return subprocess.run([str(SCRIPTS / script), *args], env={**os.environ, **env}, capture_output=True, text=True,
                          timeout=120)


async def _fresh_target():
    name = f"prcuisa_r_{uuid.uuid4().hex[:8]}"
    admin = await asyncpg.connect(ADMIN_DSN)
    await admin.execute(f'CREATE DATABASE "{name}"')
    await admin.close()
    dsn = ADMIN_DSN.replace("/postgres?", f"/{name}?")
    conn = await asyncpg.connect(dsn)
    await conn.execute(MIGRATION_FILES[0].read_text())      # Supabase stand-in: auth schema + API roles only
    await conn.close()
    return name, dsn


async def _drop(name):
    admin = await asyncpg.connect(ADMIN_DSN)
    await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
    await admin.close()


async def _fingerprint(dsn):
    conn = await asyncpg.connect(dsn)
    try:
        tables = [r["relname"] for r in await conn.fetch(
            "SELECT relname FROM pg_class WHERE relnamespace='public'::regnamespace AND relkind='r' ORDER BY 1")]
        data = {t: await conn.fetchval(
            f'SELECT md5(coalesce(string_agg(t::text, \'|\' ORDER BY t::text), \'\')) FROM public."{t}" t') for t in tables}
        data["auth.users"] = await conn.fetchval("SELECT md5(string_agg(id::text || email, '|' ORDER BY id)) FROM auth.users")
        security = {
            "rls": await conn.fetch("SELECT relname, relrowsecurity FROM pg_class WHERE relnamespace='public'::regnamespace "
                                    "AND relkind='r' ORDER BY 1"),
            "policies": await conn.fetch("SELECT tablename, policyname, cmd, roles::text[], qual FROM pg_policies "
                                         "WHERE schemaname='public' ORDER BY 1, 2"),
            "grants": await conn.fetch("SELECT table_name, grantee, privilege_type FROM information_schema.role_table_grants "
                                       "WHERE table_schema='public' AND grantee IN ('anon','authenticated') ORDER BY 1,2,3"),
            # extension members (pgcrypto) are not part of a schema dump and are not used by the app
            "functions": await conn.fetch(
                "SELECT proname, prosecdef, proconfig, array(SELECT a::text FROM unnest(proacl) a ORDER BY 1) FROM pg_proc p WHERE pronamespace='public'::regnamespace "
                "AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = p.oid AND d.deptype = 'e') ORDER BY 1"),
        }
        return data, {k: [tuple(r) for r in v] for k, v in security.items()}
    finally:
        await conn.close()


async def _seed(dsn):
    conn = await asyncpg.connect(dsn)
    org = await conn.fetchval("SELECT id FROM organizations WHERE slug='prcuisa'")
    uid = uuid.uuid4()
    await conn.execute("INSERT INTO auth.users (id, email) VALUES ($1, 'ceo@example.test')", uid)
    await conn.execute("INSERT INTO users (id, display_name) VALUES ($1, 'CEO')", uid)
    await conn.execute("INSERT INTO organization_members (organization_id, user_id, role) VALUES ($1, $2, 'owner')", org, uid)
    agent = await conn.fetchval("SELECT id FROM agents WHERE slug='arthur'")
    await conn.execute("INSERT INTO tasks (organization_id, created_by_type, title, assigned_agent_id, input_payload) "
                       "VALUES ($1, 'user', 'Ünïcode ✓ task', $2, '{\"k\": [1, 2]}')", org, agent)
    await conn.execute("INSERT INTO audit_logs (organization_id, actor_type, action, result) VALUES ($1,'system','t','success')", org)
    await conn.close()


async def test_backup_then_restore_into_an_empty_database_is_identical(migrated_db, tmp_path):
    await _seed(migrated_db)
    out = run("backup.sh", env={"BACKUP_DATABASE_URL": migrated_db, "BACKUP_DIR": str(tmp_path)})
    assert out.returncode == 0, out.stderr
    [bdir] = list(tmp_path.glob("prcuisa-*"))
    assert oct(bdir.stat().st_mode & 0o777) == "0o700"
    assert {p.name for p in bdir.iterdir()} == {"public.dump", "auth_users.dump", "manifest.tsv", "SHA256SUMS"}
    assert "postgresql://" not in out.stdout + out.stderr          # the connection string is never echoed

    name, target = await _fresh_target()
    try:
        r = run("restore.sh", str(bdir), "--yes", "--with-auth-users", env={"RESTORE_DATABASE_URL": target})
        assert r.returncode == 0, r.stderr
        assert "restore verified" in r.stdout
        src_data, src_sec = await _fingerprint(migrated_db)
        dst_data, dst_sec = await _fingerprint(target)
        assert dst_data == src_data
        assert dst_sec == src_sec
        assert all(rls for _, rls in dst_sec["rls"])
        # audit log immutability trigger came back too
        conn = await asyncpg.connect(target)
        with pytest.raises(asyncpg.RaiseError):
            await conn.execute("DELETE FROM audit_logs")
        await conn.close()

        # a second restore into the now non-empty database is refused
        again = run("restore.sh", str(bdir), "--yes", "--with-auth-users", env={"RESTORE_DATABASE_URL": target})
        assert again.returncode == 1 and "refusing: target already has" in again.stderr
    finally:
        await _drop(name)


async def test_restore_refuses_without_confirmation_or_with_a_damaged_backup(migrated_db, tmp_path):
    assert run("backup.sh", env={"BACKUP_DATABASE_URL": migrated_db, "BACKUP_DIR": str(tmp_path)}).returncode == 0
    [bdir] = list(tmp_path.glob("prcuisa-*"))
    name, target = await _fresh_target()
    try:
        r = run("restore.sh", str(bdir), env={"RESTORE_DATABASE_URL": target})
        assert r.returncode == 2 and "--yes" in r.stderr
        with open(bdir / "public.dump", "ab") as f:
            f.write(b"tampered")
        r = run("restore.sh", str(bdir), "--yes", env={"RESTORE_DATABASE_URL": target})
        assert r.returncode == 1 and "checksum mismatch" in r.stderr
        conn = await asyncpg.connect(target)
        assert await conn.fetchval("SELECT count(*) FROM pg_class WHERE relnamespace='public'::regnamespace") == 0
        await conn.close()
    finally:
        await _drop(name)
