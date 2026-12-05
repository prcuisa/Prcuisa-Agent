"""Wires the Telegram gateway, task engine, work queue and worker together. Shared by the API process and the
standalone worker so both see the same configuration."""
from __future__ import annotations

from dataclasses import dataclass, field

from app.config import Settings
from app.core.logging import get_logger
from app.orchestration.container import build_engine
from app.orchestration.queue import WorkQueue
from app.orchestration.worker import Worker
from app.telegram.notifier import TelegramNotifier
from app.telegram.setup import build_gateway

log = get_logger("bootstrap")


@dataclass
class Runtime:
    telegram: object | None = None
    telegram_bots: list = field(default_factory=list)
    engine: object | None = None
    queue: WorkQueue | None = None
    services: object | None = None

    def worker(self, settings: Settings) -> Worker | None:
        runnable = self.engine if self.engine is not None and self.engine.can_run else None
        if self.queue is None or (runnable is None and self.telegram is None):
            return None
        scheduler = None
        if runnable is not None and settings.scheduler_enabled:
            from app.orchestration.scheduler import Scheduler
            scheduler = Scheduler(runnable.repo.pool, runnable, redis=self.queue.redis)
        monitor = None
        if self.engine is not None and settings.alerts_enabled:
            from app.orchestration.monitor import Monitor, Thresholds
            breaker = getattr(getattr(self.services, "router", None), "breaker", None)
            monitor = Monitor(self.engine.repo.pool, self.engine.organization_id,
                              thresholds=Thresholds.from_settings(settings), redis=self.queue.redis, queue=self.queue,
                              notifier=self.engine.notifier, breaker=breaker)
        return Worker(self.queue, engine=runnable, telegram=self.telegram, concurrency=settings.worker_concurrency,
                      sweep_interval_s=settings.worker_sweep_interval_s, reclaim_idle_s=settings.worker_reclaim_idle_s,
                      scheduler=scheduler, schedule_interval_s=settings.scheduler_interval_s,
                      monitor=monitor, monitor_interval_s=settings.alert_check_interval_s)


async def bootstrap(settings: Settings, pool, redis, definitions, services, *, queue: WorkQueue | None = None,
                    environ=None) -> Runtime:
    if queue is None and redis is not None:
        queue = WorkQueue(redis)
    gw, statuses = await build_gateway(settings, pool, redis, definitions, services, environ=environ, queue=queue)
    if gw is not None and redis is not None:
        from app.orchestration.monitor import record_telegram_failure
        gw.on_send_error = lambda slug: record_telegram_failure(redis, slug)
    engine = None
    if pool is not None:
        notifier = TelegramNotifier(gw, settings.telegram_ceo_user_id) if gw is not None else None
        engine = await build_engine(settings, pool, services, definitions, queue, notifier)
        if gw is not None and engine.can_run:
            gw.engine = engine
    if engine is None or not engine.can_run:
        log.warning("task_engine_disabled", reason="DATABASE_URL and ANTHROPIC_API_KEY are both required to run tasks")
    if queue is None:
        log.warning("work_queue_disabled", reason="Redis not configured: tasks will not run, Telegram runs in-process")
    return Runtime(telegram=gw, telegram_bots=statuses, engine=engine, queue=queue, services=services)
