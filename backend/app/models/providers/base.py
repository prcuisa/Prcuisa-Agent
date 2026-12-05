from __future__ import annotations

from typing import Protocol

from app.models.types import Message, ProviderResponse


class ProviderError(Exception):
    retryable: bool = False

    def __init__(self, message: str, *, status: int | None = None):
        super().__init__(message)
        self.status = status


class ProviderUnavailable(ProviderError):
    """Overloaded, 5xx, timeouts, connection errors."""
    retryable = True


class ProviderRateLimited(ProviderError):
    retryable = True

    def __init__(self, message: str, *, retry_after: float | None = None, status: int | None = 429):
        super().__init__(message, status=status)
        self.retry_after = retry_after


class ProviderRequestError(ProviderError):
    """4xx that retrying will not fix (bad request, auth, permission, not found)."""


class ProviderAuthError(ProviderRequestError):
    pass


class ModelProvider(Protocol):
    name: str

    async def complete(self, *, model_id: str, system: str, messages: tuple[Message, ...],
                       max_tokens: int, effort: str | None,
                       json_schema: dict | None = None) -> ProviderResponse: ...
