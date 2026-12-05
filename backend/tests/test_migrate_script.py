"""infra/scripts/migrate.sh: applies every migration once, records it, is idempotent, refuses edited migrations.
Runs against a throw-away database prepared with the Supabase shim (as Supabase provides auth + roles)."""
import os
import shutil
import subprocess
import uuid

import asyncpg
import pytest

from tests.conftest import ADMIN_DSN, REPO

SCRIPT = REPO / "infra/scripts/migrate.sh"


@pytest.fixture
async def empty_db():
    if shutil.which("psql") is None:
        pytest.skip("psql not installed")
    try:
        admin = await asyncpg.connect(ADMIN_DSN, timeout=3)
    except Exception as exc:
        pytest.skip(f"test Postgres not reachable: {exc}")
    name = f"prcuisa_m_{uuid.uuid4().hex[:10]}"
    await admin.execute(f'CREATE DATABASE "{name}"')
    dsn = ADMIN_DSN.replace("/postgres?", f"/{name}?")
    conn = await asyncpg.connect(dsn)
    await conn.execute((REPO / "supabase/test/00_supabase_auth_shim.sql").read_text())
    await conn.close()
    yield dsn
    await admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')
    await admin.close()


def run(dsn, *args, script=SCRIPT):
    return subprocess.run(["bash", str(script), *args], capture_output=True, text=True,
                          env={**os.environ, "MIGRATE_DATABASE_URL": dsn}, timeout=120)


async def test_applies_once_records_and_is_idempotent(empty_db):
    n = len(list((REPO / "supabase/migrations").glob("*.sql")))
    assert run(empty_db).returncode == 2                                   # needs --yes
    dry = run(empty_db, "--dry-run")
    assert dry.returncode == 0 and f"{n} pending" in dry.stdout
    first = run(empty_db, "--yes")
    assert first.returncode == 0, first.stderr
    assert f"{n} applied, 0 already applied" in first.stdout
    again = run(empty_db, "--yes")
    assert again.returncode == 0 and f"0 applied, {n} already applied" in again.stdout
    c = await asyncpg.connect(empty_db)
    assert await c.fetchval("SELECT count(*) FROM prcuisa_meta.applied_migrations") == n
    assert await c.fetchval("SELECT count(*) FROM agents") == 10
    assert await c.fetchval("SELECT relrowsecurity FROM pg_class WHERE oid = 'public.alerts'::regclass")
    await c.close()
    assert "postgres" not in first.stdout.replace("prcuisa", "")           # no DSN echoed


async def test_changed_or_broken_migration_stops_and_leaves_no_partial_state(empty_db, tmp_path):
    tree = tmp_path / "repo"
    shutil.copytree(REPO / "supabase/migrations", tree / "supabase/migrations")
    (tree / "infra/scripts").mkdir(parents=True)
    script = tree / "infra/scripts/migrate.sh"
    shutil.copy(SCRIPT, script)
    assert run(empty_db, "--yes", script=script).returncode == 0
    first = sorted((tree / "supabase/migrations").glob("*.sql"))[0]
    first.write_text(first.read_text() + "\n-- edited\n")
    r = run(empty_db, "--yes", script=script)
    assert r.returncode == 1 and "CHANGED" in r.stderr
    first.write_text(first.read_text().replace("\n-- edited\n", ""))
    bad = tree / "supabase/migrations/29991231000000_broken.sql"
    bad.write_text("CREATE TABLE public.half_done (id int);\nSELECT this_is_not_valid_sql;\n")
    r = run(empty_db, "--yes", script=script)
    assert r.returncode != 0
    c = await asyncpg.connect(empty_db)
    assert await c.fetchval("SELECT to_regclass('public.half_done')") is None       # rolled back as a whole
    assert await c.fetchval("SELECT count(*) FROM prcuisa_meta.applied_migrations WHERE version = '29991231000000'") == 0
    await c.close()
