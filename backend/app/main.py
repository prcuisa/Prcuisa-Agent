from __future__ import annotations

import asyncio
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from app.api import health, telegram
from app.api.v1 import dashboard as dashboard_api
from app.config import get_settings
from app.core import db, redis
from app.core.logging import configure_logging, get_logger, request_id_var

log = get_logger("app")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    configure_logging(settings.log_level)
    from app.agents.definitions import load_definitions
    app.state.agent_definitions = load_definitions(settings.agents_dir)  # fail fast on invalid config
    pool = await db.init_pool(settings)
    redis.init_redis(settings.redis_url)
    app.state.services = None
    app.state.pool = pool
    if pool is not None and settings.anthropic_api_key is not None:
        from app.core.container import build_services
        app.state.services = build_services(settings, pool, app.state.agent_definitions)
    else:
        log.warning("agent_services_disabled", reason="DATABASE_URL and ANTHROPIC_API_KEY are both required")
    from app.orchestration.bootstrap import bootstrap
    rt = await bootstrap(settings, pool, redis.get_redis() if pool is not None else None,
                         app.state.agent_definitions, app.state.services)
    app.state.telegram, app.state.telegram_bots, app.state.engine = rt.telegram, rt.telegram_bots, rt.engine
    worker_task, stop = None, asyncio.Event()
    worker = rt.worker(settings) if settings.worker_embedded else None
    if worker is not None:
        worker_task = asyncio.create_task(worker.run(stop))
    log.info("startup", environment=settings.environment, agents=len(app.state.agent_definitions),
             agent_services=app.state.services is not None, telegram=rt.telegram is not None,
             task_engine=rt.engine is not None, embedded_worker=worker is not None)
    yield
    stop.set()
    if worker_task is not None:
        await asyncio.wait_for(worker_task, timeout=90)
    if app.state.telegram is not None:
        await app.state.telegram.aclose()
    await db.close_pool()
    await redis.close_redis()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="PRCUISA AI Workforce API",
        version="0.1.0",
        lifespan=lifespan,
        docs_url=None if settings.environment == "production" else "/docs",
        redoc_url=None,
        openapi_url=None if settings.environment == "production" else "/openapi.json",
    )
    app.add_middleware(
        CORSMiddleware, allow_origins=settings.cors_origin_list, allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE"], allow_headers=["Authorization", "Content-Type"],
    )

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        incoming = request.headers.get("x-request-id", "")
        rid = incoming if (0 < len(incoming) <= 64 and incoming.replace("-", "").isalnum()) else uuid.uuid4().hex
        token = request_id_var.set(rid)
        start = time.perf_counter()
        try:
            response = await call_next(request)
        finally:
            request_id_var.reset(token)
        response.headers["x-request-id"] = rid
        response.headers["x-content-type-options"] = "nosniff"
        response.headers["referrer-policy"] = "no-referrer"
        log.info("http_request", request_id=rid, method=request.method, path=request.url.path,
                 status=response.status_code, duration_ms=round((time.perf_counter() - start) * 1000, 2))
        return response

    app.include_router(health.router)
    app.include_router(telegram.router)
    app.include_router(dashboard_api.router)
    return app


app = create_app()
