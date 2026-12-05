"""Token bucket in Redis (atomic Lua script). Used per user per bot (Telegram) and per user per kind (API)."""
from __future__ import annotations

import time
from dataclasses import dataclass

from redis.asyncio import Redis

from app.core.logging import get_logger

log = get_logger("telegram_ratelimit")

# KEYS[1] bucket key; ARGV: capacity, refill per second, now (s, float), cost
_LUA = """
local cap = tonumber(ARGV[1])
local rate = tonumber(ARGV[2])
local now = tonumber(ARGV[3])
local cost = tonumber(ARGV[4])
local b = redis.call('HMGET', KEYS[1], 'tokens', 'ts')
local tokens = tonumber(b[1]) or cap
local ts = tonumber(b[2]) or now
tokens = math.min(cap, tokens + math.max(0, now - ts) * rate)
local allowed = 0
local wait = 0
if tokens >= cost then
  tokens = tokens - cost
  allowed = 1
else
  wait = (cost - tokens) / rate
end
redis.call('HSET', KEYS[1], 'tokens', tostring(tokens), 'ts', tostring(now))
redis.call('EXPIRE', KEYS[1], math.ceil(cap / rate) + 60)
return {allowed, tostring(wait)}
"""


@dataclass(frozen=True)
class RateDecision:
    allowed: bool
    retry_after_s: int = 0


class TokenBucketLimiter:
    def __init__(self, redis: Redis | None, *, per_minute: int, burst: int, prefix: str = "tg:rl"):
        self._redis, self._rate, self._cap, self._prefix = redis, per_minute / 60.0, burst, prefix
        self._script = redis.register_script(_LUA) if redis is not None else None

    async def hit(self, scope: str, subject: int | str) -> RateDecision:
        if self._script is None:
            return RateDecision(True)
        try:
            allowed, wait = await self._script(keys=[f"{self._prefix}:{scope}:{subject}"],
                                               args=[self._cap, self._rate, time.time(), 1])
        except Exception as exc:
            # Fail open: callers are already authenticated/allowlisted and model spend is capped by BudgetGuard.
            log.warning("rate_limiter_unavailable", error=type(exc).__name__)
            return RateDecision(True)
        return RateDecision(bool(int(allowed)), max(1, int(float(wait) + 0.999)) if not int(allowed) else 0)
