"""Minimal Telegram Bot API client (https://core.telegram.org/bots/api).

The token is part of every request URL, so errors raised here never include the URL or the underlying httpx
exception text, and the httpx logger is pinned to WARNING (app.core.logging)."""
from __future__ import annotations

import asyncio
from typing import Any

import httpx

from app.core.logging import get_logger

log = get_logger("telegram_client")

MAX_RETRY_AFTER_S = 10


class TelegramAPIError(Exception):
    def __init__(self, method: str, description: str, error_code: int | None = None,
                 retry_after: int | None = None):
        super().__init__(f"telegram {method} failed: {error_code or ''} {description}".strip())
        self.method, self.description, self.error_code, self.retry_after = method, description, error_code, retry_after


class TelegramClient:
    def __init__(self, token: str, *, base_url: str = "https://api.telegram.org", timeout_s: float = 15.0,
                 http: httpx.AsyncClient | None = None, sleep=asyncio.sleep):
        self._url = f"{base_url.rstrip('/')}/bot{token}"
        self._http = http or httpx.AsyncClient(timeout=timeout_s)
        self._owns_http = http is None
        self._sleep = sleep

    def __repr__(self) -> str:
        return "TelegramClient(<redacted>)"

    async def aclose(self) -> None:
        if self._owns_http:
            await self._http.aclose()

    async def call(self, method: str, params: dict[str, Any] | None = None, *, retries: int = 1) -> Any:
        """POST a method. Retries once on network errors, 5xx and 429 (honouring a short retry_after)."""
        attempt = 0
        while True:
            try:
                resp = await self._http.post(f"{self._url}/{method}", json=params or {})
            except httpx.HTTPError as exc:
                err = TelegramAPIError(method, f"network error ({type(exc).__name__})")
            else:
                try:
                    data = resp.json()
                except ValueError:
                    data = {"ok": False, "description": f"non-JSON response (HTTP {resp.status_code})"}
                if isinstance(data, dict) and data.get("ok"):
                    return data.get("result")
                params_ = (data or {}).get("parameters") or {}
                err = TelegramAPIError(method, str((data or {}).get("description", "unknown error"))[:300],
                                       (data or {}).get("error_code", resp.status_code),
                                       params_.get("retry_after"))
            retryable = err.error_code is None or err.error_code >= 500 or err.error_code == 429
            if attempt >= retries or not retryable or (err.retry_after or 0) > MAX_RETRY_AFTER_S:
                raise err
            attempt += 1
            await self._sleep(min(err.retry_after or attempt, MAX_RETRY_AFTER_S))

    # ---------------------------------------------------------------- methods we use
    async def get_me(self) -> dict:
        return await self.call("getMe")

    async def get_webhook_info(self) -> dict:
        return await self.call("getWebhookInfo")

    async def set_webhook(self, url: str, secret_token: str, *, max_connections: int = 10) -> bool:
        return await self.call("setWebhook", {
            "url": url, "secret_token": secret_token, "allowed_updates": ["message"],
            "drop_pending_updates": True, "max_connections": max_connections})

    async def delete_webhook(self) -> bool:
        return await self.call("deleteWebhook", {"drop_pending_updates": False})

    async def set_my_commands(self, commands: list[tuple[str, str]]) -> bool:
        return await self.call("setMyCommands", {
            "commands": [{"command": c, "description": d} for c, d in commands]})

    async def send_message(self, chat_id: int, text: str, *, reply_to_message_id: int | None = None) -> dict:
        # Plain text only (no parse_mode): model output can never inject markup or links that render.
        params: dict[str, Any] = {"chat_id": chat_id, "text": text, "link_preview_options": {"is_disabled": True}}
        if reply_to_message_id is not None:
            params["reply_parameters"] = {"message_id": reply_to_message_id, "allow_sending_without_reply": True}
        return await self.call("sendMessage", params)

    async def send_chat_action(self, chat_id: int, action: str = "typing") -> None:
        try:
            await self.call("sendChatAction", {"chat_id": chat_id, "action": action}, retries=0)
        except TelegramAPIError as exc:  # cosmetic; never fail a turn over it
            log.info("chat_action_failed", error=exc.description)
