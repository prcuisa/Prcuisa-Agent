"""Standalone worker process: python -m app.worker (set WORKER_EMBEDDED=false on the API when using it)."""
from __future__ import annotations

import asyncio
import signal

from app.agents.definitions import load_definitions
from app.config import get_settings
from app.core import db, redis
from app.core.logging import configure_logging, get_logger

log = get_logger("worker_main")


async def main() -> int:
    settings = get_settings()
    configure_logging(settings.log_level)
    definitions = load_definitions(settings.agents_dir)
    pool = await db.init_pool(settings)
    client = redis.init_redis(settings.redis_url)
    services = None
    if pool is not None and settings.anthropic_api_key is not None:
        from app.core.container import build_services
        services = build_services(settings, pool, definitions)
    from app.orchestration.bootstrap import bootstrap
    rt = await bootstrap(settings, pool, client, definitions, services)
    worker = rt.worker(settings)
    if worker is None:
        log.error("worker_not_startable", reason="needs Redis and either the task engine or Telegram configured")
        return 1
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    try:
        await worker.run(stop)
    finally:
        if rt.telegram is not None:
            await rt.telegram.aclose()
        await db.close_pool()
        await redis.close_redis()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
