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
    # Presence of keys is checked here; a live call is made by the explicit live_check CLI only.
    from app.models.providers.registry import api_key, configured_model_specs, provider_specs, split_spec
    try:
        specs = provider_specs(settings)
        names = sorted({split_spec(m, specs, settings.default_model_provider)[0] for m in configured_model_specs(settings)})
        missing = [n for n in names if specs[n].key_env and not api_key(specs[n], settings)]
    except Exception as exc:
        return ComponentHealth("model_provider", "down", detail=f"invalid provider configuration: {type(exc).__name__}")
    if missing:
        return ComponentHealth("model_provider", "not_configured",
                               detail=f"no API key for: {', '.join(missing)} (providers in use: {', '.join(names)})")
    return ComponentHealth("model_provider", "ok", detail=f"{', '.join(names)}: configured (not live-verified)")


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


async def check_worker(settings: Settings, expected: bool) -> ComponentHealth:
    """Workers write a heartbeat every sweep; 'down' when one should be running and none has reported recently."""
    client = get_redis()
    if client is None:
        return ComponentHealth("worker", "not_configured", detail="Redis not configured")
    from app.orchestration.monitor import workers_alive
    max_age = max(90.0, 3 * settings.worker_sweep_interval_s)
    try:
        alive, known = await asyncio.wait_for(workers_alive(client, max_age), 3.0)
    except Exception as exc:
        return ComponentHealth("worker", "down", detail=f"{type(exc).__name__}: {str(exc)[:200]}")
    if alive:
        return ComponentHealth("worker", "ok", detail=f"{alive} worker(s) reporting")
    if not expected:
        return ComponentHealth("worker", "not_configured", detail="no model key or bot configured: worker idles by design")
    return ComponentHealth("worker", "down", detail=f"no heartbeat in {max_age:.0f}s ({known} known)")


async def check_n8n(settings: Settings, transport=None) -> ComponentHealth:
    from app.integrations.n8n import N8nError, client_from_settings
    try:
        client = client_from_settings(settings, timeout_s=3.0, transport=transport)
    except N8nError as exc:
        return ComponentHealth("n8n", "down", detail=str(exc))
    if client is None:
        return ComponentHealth("n8n", "not_configured", detail="N8N_BASE_URL / N8N_WEBHOOK_SECRET not set")
    try:
        return await _timed("n8n", client.health())
    finally:
        await client.aclose()


async def full_report(settings: Settings, services=None, telegram=None, telegram_bots=None) -> dict:
    db, rd, wk, n8n = await asyncio.gather(
        check_database(), check_redis(), check_worker(settings, services is not None or telegram is not None),
        check_n8n(settings))
    components = [db, rd, wk, check_model_provider(settings), check_model_router(services), check_hermes(),
                  check_telegram(telegram, telegram_bots), n8n]
    critical = {"database", "redis"}
    if any(c.status == "down" for c in components if c.name in critical):
        overall: Status = "down"
    elif any(c.status in ("down", "not_configured") for c in components):
        overall = "degraded"
    else:
        overall = "ok"
    return {"status": overall, "components": [asdict(c) for c in components]}
