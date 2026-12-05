"""Membership CLI: links Supabase Auth accounts to the organization, audited; never removes the last owner."""
import uuid

import asyncpg
import pytest

from app.cli.members import add_member, list_members, remove_member


@pytest.fixture
async def pool(migrated_db):
    p = await asyncpg.create_pool(migrated_db, min_size=1, max_size=3)
    yield p
    await p.close()


async def test_add_list_change_role_remove(pool):
    ceo, bob = uuid.uuid4(), uuid.uuid4()
    await pool.execute("INSERT INTO auth.users (id, email) VALUES ($1, 'CEO@prcuisa.test'), ($2, 'bob@prcuisa.test')", ceo, bob)
    assert await add_member(pool, "prcuisa", "ceo@prcuisa.test", "owner", 123456789) == "added"
    assert await add_member(pool, "prcuisa", "bob@prcuisa.test", "viewer") == "added"
    assert await add_member(pool, "prcuisa", "bob@prcuisa.test", "admin") == "role viewer -> admin"
    ms = {m["email"]: m for m in await list_members(pool, "prcuisa")}
    assert ms["CEO@prcuisa.test"]["role"] == "owner" and ms["CEO@prcuisa.test"]["telegram_user_id"] == 123456789
    assert ms["bob@prcuisa.test"]["role"] == "admin"
    with pytest.raises(SystemExit, match="last owner"):
        await remove_member(pool, "prcuisa", "ceo@prcuisa.test")
    assert await remove_member(pool, "prcuisa", "bob@prcuisa.test") is True
    assert await remove_member(pool, "prcuisa", "bob@prcuisa.test") is False
    audit = [r["action"] for r in await pool.fetch(
        "SELECT action FROM audit_logs WHERE action LIKE 'member.%' ORDER BY created_at, id")]
    assert audit == ["member.upsert", "member.upsert", "member.upsert", "member.remove"]


async def test_unknown_account_and_bad_role_are_refused(pool):
    with pytest.raises(SystemExit, match="no Supabase Auth account"):
        await add_member(pool, "prcuisa", "ghost@prcuisa.test", "owner")
    with pytest.raises(SystemExit, match="role must be"):
        await add_member(pool, "prcuisa", "ghost@prcuisa.test", "superuser")
    with pytest.raises(SystemExit, match="not found"):
        await add_member(pool, "nope", "ghost@prcuisa.test", "owner")
