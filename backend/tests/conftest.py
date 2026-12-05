"""Test fixtures. DB tests run against a throw-away database built from the real migrations.

Set TEST_DATABASE_ADMIN_URL to a Postgres superuser DSN (local/CI only — never production).
"""
from __future__ import annotations

import os
import uuid
from pathlib import Path

import asyncpg
import pytest

REPO = Path(__file__).resolve().parents[2]
ADMIN_DSN = os.environ.get("TEST_DATABASE_ADMIN_URL", "postgresql://postgres@localhost:54329/postgres?host=/tmp")
MIGRATION_FILES = [REPO / "supabase/test/00_supabase_auth_shim.sql",
                   *sorted((REPO / "supabase/migrations").glob("*.sql"))]


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch):
    """Tests must never inherit real credentials or the host's ambient Anthropic settings."""
    for key in list(os.environ):
        if key.startswith(("ANTHROPIC_", "TELEGRAM_", "SUPABASE_", "N8N_", "DATABASE_URL")):
            monkeypatch.delenv(key, raising=False)
    from app.config import get_settings
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
async def migrated_db():
    """Create a fresh database, apply shim + all migrations, yield its DSN, drop it afterwards."""
    try:
        admin = await asyncpg.connect(ADMIN_DSN, timeout=3)
    except Exception as exc:
        pytest.skip(f"test Postgres not reachable: {exc}")
    name = f"prcuisa_t_{uuid.uuid4().hex[:10]}"
    await admin.execute(f'CREATE DATABASE "{name}"')
    dsn = ADMIN_DSN.replace("/postgres?", f"/{name}?")
    conn = await asyncpg.connect(dsn)
    try:
        for f in MIGRATION_FILES:
            await conn.execute(f.read_text(encoding="utf-8"))
    finally:
        await conn.close()
    try:
        yield dsn
    finally:
        await admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')
        await admin.close()
