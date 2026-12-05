"""Which of the ten bots are configured. Tokens and webhook secrets come from the environment variables named in
each agent's YAML (``telegram.token_env`` / ``telegram.secret_env``); they are never stored in the database."""
from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from app.agents.definitions import AgentDefinition

# BotFather tokens look like "123456789:AA...". We check the shape only, never log the value.
TOKEN_RE = re.compile(r"^\d{5,15}:[A-Za-z0-9_-]{30,64}$")
# Telegram accepts 1-256 chars of A-Z a-z 0-9 _ -. We require at least 32 so it cannot be guessed.
SECRET_RE = re.compile(r"^[A-Za-z0-9_-]{32,256}$")

BotState = Literal["configured", "missing_token", "missing_secret", "invalid_token", "invalid_secret",
                   "duplicate_token"]


@dataclass(frozen=True)
class BotConfig:
    slug: str
    token: str
    secret: str

    @property
    def bot_id(self) -> int:
        return int(self.token.split(":", 1)[0])

    def __repr__(self) -> str:  # never print secrets
        return f"BotConfig(slug={self.slug!r}, bot_id={self.bot_id})"


@dataclass(frozen=True)
class BotStatus:
    slug: str
    token_env: str
    secret_env: str
    state: BotState


def load_bots(definitions: Mapping[str, AgentDefinition],
              environ: Mapping[str, str] | None = None) -> tuple[dict[str, BotConfig], list[BotStatus]]:
    env = os.environ if environ is None else environ
    bots: dict[str, BotConfig] = {}
    statuses: list[BotStatus] = []
    seen_tokens: dict[str, str] = {}
    for slug, d in definitions.items():
        token = env.get(d.telegram.token_env, "").strip()
        secret = env.get(d.telegram.secret_env, "").strip()
        if not token:
            state: BotState = "missing_token"
        elif not TOKEN_RE.match(token):
            state = "invalid_token"
        elif token in seen_tokens:
            state = "duplicate_token"     # the same bot pasted for two agents
        elif not secret:
            state = "missing_secret"
        elif not SECRET_RE.match(secret):
            state = "invalid_secret"
        else:
            state = "configured"
        if token and TOKEN_RE.match(token):
            seen_tokens.setdefault(token, slug)
        statuses.append(BotStatus(slug, d.telegram.token_env, d.telegram.secret_env, state))
        if state == "configured":
            bots[slug] = BotConfig(slug=slug, token=token, secret=secret)
    return bots, statuses


def webhook_url(public_api_base_url: str, slug: str) -> str:
    return f"{public_api_base_url.rstrip('/')}/telegram/webhook/{slug}"
