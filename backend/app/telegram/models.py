"""The parts of a Telegram Update we read. Unknown fields are ignored; what we use is validated."""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class _Base(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)


class TgUser(_Base):
    id: int
    is_bot: bool = False
    username: str | None = Field(default=None, max_length=64)


class TgChat(_Base):
    id: int
    type: str = Field(max_length=32)


class TgMessage(_Base):
    message_id: int
    date: int
    chat: TgChat
    from_: TgUser | None = Field(default=None, alias="from")
    text: str | None = Field(default=None, max_length=8192)


class TgUpdate(_Base):
    update_id: int = Field(ge=0)
    message: TgMessage | None = None
