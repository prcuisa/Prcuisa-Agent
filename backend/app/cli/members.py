"""Dashboard members: link a Supabase Auth account to the organization with a role. Audited.

    python -m app.cli.members list
    python -m app.cli.members add --email ceo@prcuisa.com --role owner [--telegram-id 123456789]
    python -m app.cli.members remove --email someone@prcuisa.com --yes

The account must already exist in Supabase Auth (Dashboard -> Authentication -> Add user, or the user signs up
and is confirmed). Needs DATABASE_URL (the backend's privileged connection). Roles: owner, admin, viewer.
Writes in the studio additionally need MFA (TOTP) enrolled by the user (REQUIRE_MFA_FOR_WRITES).
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys

import asyncpg

from app.repositories.audit import AuditEvent, PgAuditSink

ROLES = ("owner", "admin", "viewer")


async def _org(conn, slug: str):
    org = await conn.fetchval("SELECT id FROM organizations WHERE slug = $1", slug)
    if org is None:
        raise SystemExit(f"organization {slug!r} not found (is the seed migration applied?)")
    return org


async def list_members(pool, slug: str) -> list[dict]:
    async with pool.acquire() as c:
        org = await _org(c, slug)
        rows = await c.fetch(
            """SELECT au.email, m.role::text AS role, u.telegram_user_id, m.created_at FROM organization_members m
               JOIN users u ON u.id = m.user_id JOIN auth.users au ON au.id = u.id
               WHERE m.organization_id = $1 ORDER BY m.created_at""", org)
    return [dict(r) for r in rows]


async def add_member(pool, slug: str, email: str, role: str, telegram_id: int | None = None) -> str:
    if role not in ROLES:
        raise SystemExit(f"role must be one of {', '.join(ROLES)}")
    async with pool.acquire() as c, c.transaction():
        org = await _org(c, slug)
        uid = await c.fetchval("SELECT id FROM auth.users WHERE lower(email) = lower($1)", email)
        if uid is None:
            raise SystemExit(f"no Supabase Auth account with email {email!r}: create it in Supabase first")
        await c.execute(
            """INSERT INTO users (id, display_name, telegram_user_id) VALUES ($1, $2, $3)
               ON CONFLICT (id) DO UPDATE SET telegram_user_id = coalesce(EXCLUDED.telegram_user_id, users.telegram_user_id)""",
            uid, email.split("@")[0], telegram_id)
        prev = await c.fetchval("SELECT role::text FROM organization_members WHERE organization_id=$1 AND user_id=$2", org, uid)
        await c.execute(
            """INSERT INTO organization_members (organization_id, user_id, role) VALUES ($1, $2, $3::member_role)
               ON CONFLICT (organization_id, user_id) DO UPDATE SET role = EXCLUDED.role""", org, uid, role)
    await PgAuditSink(pool).write(AuditEvent(organization_id=org, actor_type="system", action="member.upsert",
                                             result="success", target_type="user", target_id=str(uid),
                                             detail={"role": role, "previous_role": prev, "via": "cli"}))
    return "added" if prev is None else f"role {prev} -> {role}"


async def remove_member(pool, slug: str, email: str) -> bool:
    async with pool.acquire() as c:
        org = await _org(c, slug)
        uid = await c.fetchval("SELECT id FROM auth.users WHERE lower(email) = lower($1)", email)
        if uid is None:
            return False
        owners = await c.fetchval("SELECT count(*) FROM organization_members WHERE organization_id=$1 AND role='owner'", org)
        role = await c.fetchval("SELECT role::text FROM organization_members WHERE organization_id=$1 AND user_id=$2", org, uid)
        if role == "owner" and owners <= 1:
            raise SystemExit("refusing to remove the last owner")
        n = await c.execute("DELETE FROM organization_members WHERE organization_id=$1 AND user_id=$2", org, uid)
    if n.endswith(" 0"):
        return False
    await PgAuditSink(pool).write(AuditEvent(organization_id=org, actor_type="system", action="member.remove",
                                             result="success", target_type="user", target_id=str(uid),
                                             detail={"via": "cli"}))
    return True


async def _main(args) -> int:
    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        print("DATABASE_URL is not set", file=sys.stderr)
        return 2
    slug = os.environ.get("PRCUISA_ORGANIZATION_SLUG", "prcuisa")
    from app.core.db import connect_kwargs
    pool = await asyncpg.create_pool(dsn, min_size=1, max_size=2, **connect_kwargs(dsn))
    try:
        if args.cmd == "list":
            for m in await list_members(pool, slug):
                print(f"{m['role']:<7} {m['email']}" + (f"  telegram={m['telegram_user_id']}" if m["telegram_user_id"] else ""))
        elif args.cmd == "add":
            print(await add_member(pool, slug, args.email, args.role, args.telegram_id))
        elif args.cmd == "remove":
            if not args.yes:
                print("removing a member needs --yes", file=sys.stderr)
                return 2
            print("removed" if await remove_member(pool, slug, args.email) else "not a member")
    finally:
        await pool.close()
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    a = sub.add_parser("add")
    a.add_argument("--email", required=True)
    a.add_argument("--role", required=True, choices=ROLES)
    a.add_argument("--telegram-id", type=int)
    r = sub.add_parser("remove")
    r.add_argument("--email", required=True)
    r.add_argument("--yes", action="store_true")
    return asyncio.run(_main(p.parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main())
