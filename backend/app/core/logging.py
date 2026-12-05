"""Structured JSON logging with request/agent/task/org context carried in contextvars."""
from __future__ import annotations

import logging
import re
import sys
from contextvars import ContextVar

import structlog

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)
agent_id_var: ContextVar[str | None] = ContextVar("agent_id", default=None)
task_id_var: ContextVar[str | None] = ContextVar("task_id", default=None)
organization_id_var: ContextVar[str | None] = ContextVar("organization_id", default=None)

_SENSITIVE_KEYS = ("token", "secret", "password", "api_key", "authorization")


def _add_context(_, __, event_dict: dict) -> dict:
    for key, var in (("request_id", request_id_var), ("agent_id", agent_id_var),
                     ("task_id", task_id_var), ("organization_id", organization_id_var)):
        value = var.get()
        if value is not None:
            event_dict.setdefault(key, value)
    return event_dict


# Telegram bot tokens appear inside API URLs (https://api.telegram.org/bot<token>/method).
_BOT_TOKEN_RE = re.compile(r"(?<!\d)\d{5,15}:[A-Za-z0-9_-]{30,}")
_ANTHROPIC_KEY_RE = re.compile(r"sk-ant-[A-Za-z0-9_-]{8,}")


def redact_text(value: str) -> str:
    return _ANTHROPIC_KEY_RE.sub("[REDACTED]", _BOT_TOKEN_RE.sub("[REDACTED]", value))


def _redact(_, __, event_dict: dict) -> dict:
    for key in list(event_dict):
        if any(s in key.lower() for s in _SENSITIVE_KEYS):
            event_dict[key] = "[REDACTED]"
        elif isinstance(event_dict[key], str):
            event_dict[key] = redact_text(event_dict[key])
    return event_dict


# Third-party loggers that write prompts / conversation content (full request bodies at DEBUG, turn
# previews at INFO). Pinned to WARNING regardless of LOG_LEVEL so user content never reaches logs.
# httpx logs full request URLs at INFO, and Telegram URLs contain the bot token.
CONTENT_LOGGERS = ("anthropic", "httpx", "httpcore", "agent", "run_agent", "tools", "model_tools", "hermes_cli",
                   "hermes_logging", "gateway", "providers", "plugins", "toolsets", "cron", "acp_adapter")


def quiet_content_loggers() -> None:
    for name in CONTENT_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)


def configure_logging(level: str = "INFO") -> None:
    logging.basicConfig(format="%(message)s", stream=sys.stdout, level=level.upper())
    quiet_content_loggers()
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            _add_context,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            _redact,
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.getLevelName(level.upper())),
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )


def get_logger(name: str | None = None):
    return structlog.get_logger(name)
