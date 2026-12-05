"""Worker: consumes the task and Telegram streams, and runs periodic maintenance.

At-least-once delivery: a message is acknowledged after its handler returns (handlers log their own failures).
Messages left unacknowledged by a dead consumer are reclaimed after ``reclaim_idle_s``; Postgres claims make the
redelivery harmless. Runs as its own process (``python -m app.worker``) or inside the API (WORKER_EMBEDDED=true).
"""
from __future__ import annotations

import asyncio
import json
import socket
from uuid import UUID

from app.core.logging import get_logger
from app.orchestration.monitor import Finding, worker_heartbeat, worker_started, worker_stopped
from app.orchestration.queue import QueueMessage, WorkQueue

log = get_logger("worker")


class Worker:
    def __init__(self, queue: WorkQueue, *, engine=None, telegram=None, concurrency: int = 4,
                 sweep_interval_s: float = 5.0, reclaim_idle_s: float = 900.0, consumer: str | None = None,
                 scheduler=None, schedule_interval_s: float = 30.0, monitor=None, monitor_interval_s: float = 60.0):
        self.queue, self.engine, self.telegram, self.scheduler = queue, engine, telegram, scheduler
        self.monitor, self._monitor_interval, self._last_monitor = monitor, monitor_interval_s, float("inf")
        self._host = queue.prefix + socket.gethostname()      # liveness key; restarts keep the container hostname
        self._schedule_interval, self._last_schedule = schedule_interval_s, float("-inf")
        self.consumer = consumer or f"{socket.gethostname()}-{id(self) % 10_000}"
        self._sem = asyncio.Semaphore(concurrency)
        self._sweep_interval, self._reclaim_idle_ms = sweep_interval_s, int(reclaim_idle_s * 1000)
        self._inflight: set[asyncio.Task] = set()

    async def run(self, stop: asyncio.Event) -> None:
        await self.queue.ensure_groups()
        log.info("worker_started", consumer=self.consumer, engine=self.engine is not None,
                 telegram=self.telegram is not None, monitor=self.monitor is not None)
        loop = asyncio.get_running_loop()
        await self._mark_started()
        self._last_monitor = loop.time()          # first evaluation after one interval
        last_sweep = 0.0
        while not stop.is_set():
            try:
                if loop.time() - last_sweep >= self._sweep_interval:
                    last_sweep = loop.time()
                    await self.maintenance()
                for msg in await self.queue.read(self.consumer, count=10, block_ms=500):
                    await self._sem.acquire()
                    t = asyncio.create_task(self._handle(msg))
                    self._inflight.add(t)
                    t.add_done_callback(self._inflight.discard)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.error("worker_loop_error", error=f"{type(exc).__name__}: {str(exc)[:300]}")
                await asyncio.sleep(1)
        await self.drain()
        try:
            await worker_stopped(self.queue.redis, self._host)
        except Exception as exc:
            log.warning("worker_liveness_failed", error=str(exc)[:200])
        log.info("worker_stopped", consumer=self.consumer)

    async def _mark_started(self) -> None:
        try:
            unclean = await worker_started(self.queue.redis, self._host)
        except Exception as exc:
            log.warning("worker_liveness_failed", error=str(exc)[:200])
            return
        if unclean:
            log.error("worker_unclean_restart", host=self._host)
            if self.monitor is not None:
                try:
                    await self.monitor.event(Finding(
                        "event.worker_restart", "warning",
                        "A worker restarted without a clean stop (crash, OOM or kill). Check the worker logs."))
                except Exception as exc:
                    log.error("monitor_event_failed", error=str(exc)[:200])

    async def drain(self, timeout: float = 60.0) -> None:
        if self._inflight:
            await asyncio.wait(set(self._inflight), timeout=timeout)

    async def maintenance(self) -> None:
        try:
            await worker_heartbeat(self.queue.redis, self._host)
        except Exception as exc:
            log.warning("worker_liveness_failed", error=str(exc)[:200])
        if self.engine is not None:
            stats = await self.engine.sweep()
            if any(stats.values()):
                log.info("worker_sweep", **stats)
        loop = asyncio.get_running_loop()
        if self.scheduler is not None and loop.time() - self._last_schedule >= self._schedule_interval:
            self._last_schedule = loop.time()
            try:
                stats = await self.scheduler.tick()
                if any(stats.values()):
                    log.info("scheduler_tick", **stats)
            except Exception as exc:
                log.error("scheduler_tick_failed", error=f"{type(exc).__name__}: {str(exc)[:300]}")
        if self.monitor is not None and loop.time() - self._last_monitor >= self._monitor_interval:
            self._last_monitor = loop.time()
            try:
                stats = await self.monitor.tick()
                if stats["opened"] or stats["resolved"]:
                    log.info("monitor_tick", **stats)
            except Exception as exc:
                log.error("monitor_tick_failed", error=f"{type(exc).__name__}: {str(exc)[:300]}")
        for msg in await self.queue.reclaim(self.consumer, self._reclaim_idle_ms):
            log.warning("message_reclaimed", stream=msg.stream, id=msg.id)
            await self._sem.acquire()
            t = asyncio.create_task(self._handle(msg))
            self._inflight.add(t)
            t.add_done_callback(self._inflight.discard)

    async def _handle(self, msg: QueueMessage) -> None:
        try:
            if msg.stream == self.queue.tasks_stream:
                if self.engine is None:
                    log.warning("task_message_without_engine", id=msg.id)   # left pending for a capable worker
                    return
                await self.engine.run(UUID(msg.fields["task_id"]))
            elif msg.stream == self.queue.telegram_stream:
                if self.telegram is None:
                    log.warning("telegram_message_without_gateway", id=msg.id)
                    return
                from app.telegram.models import TgUpdate
                update = TgUpdate.model_validate(json.loads(msg.fields["update"]))
                await self.telegram.process(msg.fields["slug"], update)
            await self.queue.ack(msg)
        except Exception as exc:
            log.error("message_failed", stream=msg.stream, id=msg.id, error=f"{type(exc).__name__}: {str(exc)[:300]}")
            await self.queue.ack(msg)   # task state lives in Postgres; the sweep re-enqueues what is still QUEUED
        finally:
            self._sem.release()
