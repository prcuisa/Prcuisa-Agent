"""Per-model circuit breaker: after N consecutive retryable failures, skip the model for a cool-down."""
from __future__ import annotations

import time
from dataclasses import dataclass, field


@dataclass
class CircuitBreaker:
    failure_threshold: int = 3
    cooldown_s: float = 60.0
    _failures: dict[str, int] = field(default_factory=dict)
    _open_until: dict[str, float] = field(default_factory=dict)
    clock: callable = time.monotonic

    def available(self, model_id: str) -> bool:
        until = self._open_until.get(model_id)
        if until is None:
            return True
        if self.clock() >= until:          # half-open: allow a trial request
            del self._open_until[model_id]
            self._failures[model_id] = self.failure_threshold - 1
            return True
        return False

    def success(self, model_id: str) -> None:
        self._failures.pop(model_id, None)
        self._open_until.pop(model_id, None)

    def failure(self, model_id: str) -> None:
        n = self._failures.get(model_id, 0) + 1
        self._failures[model_id] = n
        if n >= self.failure_threshold:
            self._open_until[model_id] = self.clock() + self.cooldown_s

    def state(self) -> dict[str, str]:
        return {m: "open" for m in self._open_until} | {m: "closed" for m in self._failures if m not in self._open_until}
