"""asyncpg pool. All queries in the codebase use $n parameters; string-built SQL is not allowed."""
from __future__ import annotations

import asyncpg

from app.config import Settings

_pool: asyncpg.Pool | None = None


def connect_kwargs(dsn: str) -> dict:
    """Supabase's transaction pooler (port 6543) cannot keep prepared statements between transactions, so asyncpg's
    statement cache must be off there. The session pooler (port 5432) and direct connections keep it on."""
    from urllib.parse import urlparse
    try:
        port = urlparse(dsn).port
    except ValueError:
        port = None
    return {"statement_cache_size": 0} if port == 6543 else {}


async def init_pool(settings: Settings) -> asyncpg.Pool | None:
    global _pool
    if settings.database_url is None:
        return None
    _pool = await asyncpg.create_pool(
        dsn=settings.database_url.get_secret_value(), min_size=1, max_size=10, command_timeout=30,
        server_settings={"application_name": "prcuisa-backend", "timezone": "UTC"},
        **connect_kwargs(settings.database_url.get_secret_value()),
    )
    return _pool


def get_pool() -> asyncpg.Pool | None:
    return _pool


async def close_pool() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None
