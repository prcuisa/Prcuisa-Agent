"""Delivers task-engine messages over Telegram: replies to the chat a task came from, and approval requests to
the CEO through the coordinator's bot."""
from __future__ import annotations

from app.telegram.gateway import TelegramGateway


class TelegramNotifier:
    def __init__(self, gateway: TelegramGateway, ceo_user_id: int | None, coordinator_slug: str = "arthur"):
        self._gw, self._ceo, self._coord = gateway, ceo_user_id, coordinator_slug

    async def task_reply(self, task, text: str) -> None:
        o = task.origin
        if o.get("channel") != "telegram" or o.get("bot") not in self._gw.bots:
            return
        await self._gw.send_text(o["bot"], int(o["chat_id"]), text, reply_to=o.get("message_id"))

    async def ceo(self, text: str) -> None:
        # A private chat's id equals the user's id; it works once the CEO has pressed Start in the bot.
        if self._ceo and self._coord in self._gw.bots:
            await self._gw.send_text(self._coord, self._ceo, text)
