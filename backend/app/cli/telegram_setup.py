"""Telegram bot onboarding.

    uv run python -m app.cli.telegram_setup                     # = --check: read-only report for all ten bots
    uv run python -m app.cli.telegram_setup --check --record    # also store status/username in agent_channels
    uv run python -m app.cli.telegram_setup --register --yes    # setWebhook + setMyCommands for configured bots
    uv run python -m app.cli.telegram_setup --delete-webhook --yes --agent nova

--check calls only getMe and getWebhookInfo. --register and --delete-webhook change state on Telegram, so they
need --yes. Tokens are never printed. Exit code 0 when every configured bot checks out, 1 otherwise, 2 on usage
errors.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Mapping

from app.agents.definitions import load_definitions
from app.config import get_settings
from app.telegram.bots import BotConfig, BotStatus, load_bots, webhook_url
from app.telegram.client import TelegramAPIError, TelegramClient
from app.telegram.gateway import COMMANDS


async def check_bot(client: TelegramClient, bot: BotConfig, expected_url: str) -> dict:
    out: dict = {"slug": bot.slug, "ok": False, "username": None, "problems": []}
    try:
        me = await client.get_me()
    except TelegramAPIError as exc:
        out["problems"].append(f"getMe failed: {exc.description}")
        return out
    out["username"] = me.get("username")
    if not me.get("is_bot"):
        out["problems"].append("token does not belong to a bot")
    if me.get("id") != bot.bot_id:
        out["problems"].append("getMe id does not match the token")
    try:
        info = await client.get_webhook_info()
    except TelegramAPIError as exc:
        out["problems"].append(f"getWebhookInfo failed: {exc.description}")
        return out
    out["webhook"] = info.get("url") or "(none)"
    out["pending"] = info.get("pending_update_count", 0)
    if info.get("url") != expected_url:
        out["problems"].append(f"webhook is {info.get('url') or 'not set'}, expected {expected_url}")
    if info.get("url") and info.get("allowed_updates") not in ([], ["message"], None):
        out["problems"].append(f"allowed_updates is {info.get('allowed_updates')}, expected ['message']")
    if info.get("last_error_message"):
        out["problems"].append(f"last delivery error: {info['last_error_message']}")
    out["ok"] = not out["problems"]
    return out


async def run(args, environ: Mapping[str, str] | None = None) -> int:
    s = get_settings()
    defs = load_definitions(s.agents_dir)
    bots, statuses = load_bots(defs, environ)
    if args.agent:
        if args.agent not in defs:
            print(f"unknown agent: {args.agent}", file=sys.stderr)
            return 2
        bots = {k: v for k, v in bots.items() if k == args.agent}
        statuses = [st for st in statuses if st.slug == args.agent]
    mutating = args.register or args.delete_webhook
    if mutating and not args.yes:
        print("This changes webhook settings on Telegram. Re-run with --yes to confirm.", file=sys.stderr)
        return 2
    if args.register and not s.public_api_base_url.startswith("https://"):
        print("PUBLIC_API_BASE_URL must be https:// for Telegram webhooks.", file=sys.stderr)
        return 2

    _print_config(statuses)
    clients = {slug: TelegramClient(b.token, base_url=s.telegram_api_base_url) for slug, b in bots.items()}
    failures = 0
    results: list[dict] = []
    try:
        seen_ids: dict[int, str] = {}
        for slug, bot in bots.items():
            if bot.bot_id in seen_ids:
                print(f"  {slug}: FAIL same bot as {seen_ids[bot.bot_id]}")
                failures += 1
                continue
            seen_ids[bot.bot_id] = slug
            client, url = clients[slug], webhook_url(s.public_api_base_url, slug)
            if args.register:
                try:
                    await client.set_webhook(url, bot.secret)
                    await client.set_my_commands(COMMANDS)
                    print(f"  {slug}: webhook registered -> {url}")
                except TelegramAPIError as exc:
                    print(f"  {slug}: FAIL register: {exc.description}")
                    failures += 1
                    continue
            elif args.delete_webhook:
                try:
                    await client.delete_webhook()
                    print(f"  {slug}: webhook deleted")
                except TelegramAPIError as exc:
                    print(f"  {slug}: FAIL delete: {exc.description}")
                    failures += 1
                continue
            r = await check_bot(client, bot, url)
            results.append(r)
            status = "OK  " if r["ok"] else "FAIL"
            print(f"  {slug}: {status} @{r['username'] or '?'} webhook={r.get('webhook', '?')} pending={r.get('pending', '?')}")
            for p in r["problems"]:
                print(f"        - {p}")
            failures += not r["ok"]
    finally:
        for c in clients.values():
            await c.aclose()

    if args.record:
        await _record(s, results, statuses)
    if not s.telegram_ceo_user_id:
        print("\nWARNING: TELEGRAM_CEO_USER_ID is not set; the bots will ignore every message.")
    print(f"\n{len(bots)} configured, {failures} failing, {sum(st.state == 'missing_token' for st in statuses)} without a token")
    return 1 if failures else 0


def _print_config(statuses: list[BotStatus]) -> None:
    print("Configuration (from environment):")
    for st in statuses:
        hint = {"missing_token": f"set {st.token_env}", "missing_secret": f"set {st.secret_env} (openssl rand -hex 32)",
                "invalid_token": f"{st.token_env} is not a BotFather token", "duplicate_token": "same token as another agent",
                "invalid_secret": f"{st.secret_env} must be 32-256 chars of A-Z a-z 0-9 _ -"}.get(st.state, "")
        print(f"  {st.slug:<8} {st.state:<16} {hint}")
    print()


async def _record(s, results: list[dict], statuses: list[BotStatus]) -> None:
    from app.core import db
    from app.telegram.repository import TelegramRepository
    pool = await db.init_pool(s)
    if pool is None:
        print("--record needs DATABASE_URL", file=sys.stderr)
        return
    try:
        repo = TelegramRepository(pool)
        org = await repo.organization_id(s.organization_slug)
        ids = await repo.agent_ids(org)
        by_slug = {r["slug"]: r for r in results}
        for st in statuses:
            r = by_slug.get(st.slug)
            if r is None:
                await repo.record_channel_check(ids[st.slug], "unconfigured" if st.state == "missing_token" else "error",
                                                None, None if st.state == "missing_token" else st.state)
            else:
                await repo.record_channel_check(ids[st.slug], "connected" if r["ok"] else "error", r["username"],
                                                "; ".join(r["problems"])[:500] or None)
        print("Recorded channel status in agent_channels.")
    finally:
        await db.close_pool()


def parse_args(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="read-only check (default)")
    mode.add_argument("--register", action="store_true", help="set webhook + commands (needs --yes)")
    mode.add_argument("--delete-webhook", action="store_true", help="remove webhook (needs --yes)")
    p.add_argument("--agent", help="limit to one agent slug")
    p.add_argument("--yes", action="store_true", help="confirm a change on Telegram")
    p.add_argument("--record", action="store_true", help="store results in agent_channels (needs DATABASE_URL)")
    return p.parse_args(argv)


if __name__ == "__main__":
    sys.exit(asyncio.run(run(parse_args())))
