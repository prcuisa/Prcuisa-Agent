"""Builds the Telegram gateway at startup from the environment. Returns None (and logs why) when nothing is
configured, so the API still starts without bot tokens."""
from __future__ import annotations

from collections.abc import Mapping

import asyncpg
from redis.asyncio import Redis

from app.agents.definitions import AgentDefinition
from app.config import Settings
from app.core.logging import get_logger
from app.repositories.audit import PgAuditSink
from app.telegram.bots import BotStatus, load_bots
from app.telegram.client import TelegramClient
from app.telegram.gateway import AccessPolicy, TelegramGateway
from app.telegram.ratelimit import TokenBucketLimiter
from app.telegram.repository import TelegramRepository

log = get_logger("telegram_setup")


async def build_gateway(settings: Settings, pool: asyncpg.Pool | None, redis: Redis | None,
                        definitions: Mapping[str, AgentDefinition], services=None,
                        environ: Mapping[str, str] | None = None, queue=None) -> tuple[TelegramGateway | None, list[BotStatus]]:
    bots, statuses = load_bots(definitions, environ)
    for st in statuses:
        if st.state not in ("configured", "missing_token"):
            log.warning("telegram_bot_misconfigured", agent=st.slug, state=st.state, token_env=st.token_env)
    if not bots:
        log.info("telegram_disabled", reason="no bot has both a valid token and webhook secret")
        return None, statuses
    if pool is None:
        log.warning("telegram_disabled", reason="DATABASE_URL is required for update de-duplication")
        return None, statuses
    if not settings.allowed_telegram_user_ids:
        log.warning("telegram_no_allowlist", reason="TELEGRAM_CEO_USER_ID is not set: every message will be ignored")
    repo = TelegramRepository(pool)
    org = await repo.organization_id(settings.organization_slug)
    if org is None:
        raise RuntimeError(f"organization '{settings.organization_slug}' not found; apply the seed migration")
    agent_ids = await repo.agent_ids(org)
    missing = [s for s in bots if s not in agent_ids]
    if missing:
        raise RuntimeError(f"bots configured for agents missing from the database: {missing}")
    clients = {s: TelegramClient(b.token, base_url=settings.telegram_api_base_url,
                                 timeout_s=settings.telegram_send_timeout_s) for s, b in bots.items()}
    gw = TelegramGateway(
        bots=bots, clients=clients, definitions=definitions, repo=repo, audit=PgAuditSink(pool),
        policy=AccessPolicy(settings.telegram_ceo_user_id, settings.allowed_telegram_user_ids),
        limiter=TokenBucketLimiter(redis, per_minute=settings.telegram_rate_limit_per_minute,
                                   burst=settings.telegram_rate_limit_burst),
        organization_id=org, agent_ids=agent_ids, services=services, tz=settings.timezone,
        max_body_bytes=settings.telegram_max_body_bytes, reply_max_chunks=settings.telegram_reply_max_chunks,
        queue=queue)
    log.info("telegram_enabled", bots=sorted(bots), agent_services=services is not None)
    return gw, statuses
