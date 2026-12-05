"""Component health checks. Each check reports real state; nothing is assumed healthy."""
from __future__ import annotations

import asyncio
import time
from dataclasses import asdict, dataclass
from typing import Literal

from app.config import Settings
from app.core.db import get_pool
from app.core.redis import get_redis

Status = Literal["ok", "degraded", "down", "not_configured"]


@dataclass
class ComponentHealth:
    name: str
    status: Status
    latency_ms: float | None = None
    detail: str | None = None


async def _timed(name: str, coro, timeout: float = 3.0) -> ComponentHealth:
    start = time.perf_counter()
    try:
        detail = await asyncio.wait_for(coro, timeout)
        return ComponentHealth(name, "ok", round((time.perf_counter() - start) * 1000, 2), detail)
    except Exception as exc:  # report, never raise from a health check
        return ComponentHealth(name, "down", round((time.perf_counter() - start) * 1000, 2),
                               f"{type(exc).__name__}: {str(exc)[:200]}")


async def check_database() -> ComponentHealth:
    pool = get_pool()
    if pool is None:
        return ComponentHealth("database", "not_configured", detail="DATABASE_URL not set")

    async def q():
        async with pool.acquire() as conn:
            n = await conn.fetchval("SELECT count(*) FROM public.agents")
            return f"{n} agents registered"
    return await _timed("database", q())


async def check_redis() -> ComponentHealth:
    client = get_redis()
    if client is None:
        return ComponentHealth("redis", "not_configured")

    async def q():
        await client.ping()
        return "PONG"
    return await _timed("redis", q())


def check_model_provider(settings: Settings) -> ComponentHealth:
    # Presence of a key is checked here; a live call is made by the explicit /health/deep endpoint only.
    if settings.anthropic_api_key is None:
        return ComponentHealth("model_provider", "not_configured", detail="ANTHROPIC_API_KEY not set")
    return ComponentHealth("model_provider", "ok", detail="key configured (not live-verified)")


def check_hermes() -> ComponentHealth:
    try:
        import importlib.metadata as md

        version = md.version("hermes-agent")
        from run_agent import AIAgent  # noqa: F401  (import check only)
        return ComponentHealth("hermes_runtime", "ok", detail=f"hermes-agent {version} importable")
    except Exception as exc:
        return ComponentHealth("hermes_runtime", "down", detail=f"{type(exc).__name__}: {exc}"[:200])


def check_model_router(services) -> ComponentHealth:
    if services is None:
        return ComponentHealth("model_router", "not_configured", detail="agent services not started")
    open_circuits = [m for m, st in services.router.breaker.state().items() if st == "open"]
    if open_circuits:
        return ComponentHealth("model_router", "degraded", detail=f"circuit open: {', '.join(open_circuits)}")
    return ComponentHealth("model_router", "ok", detail="all model circuits closed")


def check_telegram(gateway, statuses) -> ComponentHealth:
    """Configuration only (no calls to Telegram here; `python -m app.cli.telegram_setup --check` does that)."""
    statuses = statuses or []
    configured = sum(s.state == "configured" for s in statuses)
    problems = sorted(f"{s.slug}:{s.state}" for s in statuses if s.state not in ("configured", "missing_token"))
    detail = f"{configured}/{len(statuses)} bots configured" + (f"; problems: {', '.join(problems)}" if problems else "")
    if gateway is None:
        return ComponentHealth("telegram", "not_configured", detail=detail)
    return ComponentHealth("telegram", "degraded" if problems else "ok", detail=detail)


async def full_report(settings: Settings, services=None, telegram=None, telegram_bots=None) -> dict:
    db, rd = await asyncio.gather(check_database(), check_redis())
    components = [db, rd, check_model_provider(settings), check_model_router(services), check_hermes(),
                  check_telegram(telegram, telegram_bots)]
    critical = {"database", "redis"}
    if any(c.status == "down" for c in components if c.name in critical):
        overall: Status = "down"
    elif any(c.status in ("down", "not_configured") for c in components):
        overall = "degraded"
    else:
        overall = "ok"
    return {"status": overall, "components": [asdict(c) for c in components]}
