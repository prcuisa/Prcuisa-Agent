"""Redis Streams work queue (ADR-006). Messages only carry identifiers; Postgres decides whether work may run,
so a duplicated or redelivered message is harmless (the claim in Postgres fails)."""
from __future__ import annotations

import json
from dataclasses import dataclass

from redis.asyncio import Redis
from redis.exceptions import ResponseError

from app.core.logging import get_logger

log = get_logger("queue")

TASKS_STREAM = "prcuisa:tasks"
TELEGRAM_STREAM = "prcuisa:telegram"
GROUP = "workers"


@dataclass(frozen=True)
class QueueMessage:
    stream: str
    id: str
    fields: dict


class WorkQueue:
    def __init__(self, redis: Redis, *, prefix: str = "", maxlen: int = 100_000):
        self.redis, self.prefix = redis, prefix
        self.tasks_stream, self.telegram_stream = prefix + TASKS_STREAM, prefix + TELEGRAM_STREAM
        self._maxlen = maxlen

    async def ensure_groups(self) -> None:
        for stream in (self.tasks_stream, self.telegram_stream):
            try:
                await self.redis.xgroup_create(stream, GROUP, id="0", mkstream=True)
            except ResponseError as exc:
                if "BUSYGROUP" not in str(exc):
                    raise

    async def enqueue_task(self, task_id) -> None:
        await self.redis.xadd(self.tasks_stream, {"task_id": str(task_id)}, maxlen=self._maxlen, approximate=True)

    async def enqueue_telegram(self, slug: str, update: dict) -> None:
        await self.redis.xadd(self.telegram_stream, {"slug": slug, "update": json.dumps(update)},
                              maxlen=self._maxlen, approximate=True)

    async def read(self, consumer: str, count: int = 10, block_ms: int = 1000) -> list[QueueMessage]:
        resp = await self.redis.xreadgroup(GROUP, consumer, {self.tasks_stream: ">", self.telegram_stream: ">"},
                                           count=count, block=block_ms)
        return [QueueMessage(stream, mid, fields) for stream, entries in (resp or []) for mid, fields in entries]

    async def reclaim(self, consumer: str, min_idle_ms: int, count: int = 20) -> list[QueueMessage]:
        """Messages delivered to a consumer that died before acknowledging them."""
        out: list[QueueMessage] = []
        for stream in (self.tasks_stream, self.telegram_stream):
            res = await self.redis.xautoclaim(stream, GROUP, consumer, min_idle_time=min_idle_ms, start_id="0-0",
                                              count=count)
            out += [QueueMessage(stream, mid, fields) for mid, fields in (res[1] or []) if fields]
        return out

    async def ack(self, msg: QueueMessage) -> None:
        await self.redis.xack(msg.stream, GROUP, msg.id)
