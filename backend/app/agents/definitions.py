"""Typed agent definitions loaded from agents/definitions/*.yaml (the registry's source of truth)."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.config import AGENT_SLUGS

# Toolsets that exist in hermes-agent 0.19.0 and that we are willing to grant at all.
# (Hermes also has e.g. computer_use, browser, messaging toolsets — deliberately never granted.)
ALLOWED_HERMES_TOOLSETS = frozenset({"web", "file", "terminal", "code_execution", "vision", "todo"})

# Toolsets that read/write files or run commands (verified: Hermes "file" = read_file, write_file, patch,
# search_files; "terminal" = terminal, process).
WORKSPACE_TOOLSETS = frozenset({"file", "terminal", "code_execution"})

# Actions that must always go through the approval engine (brief §9).
APPROVAL_REQUIRED_TOOLS = frozenset({
    "deploy.production", "deploy.workflow", "database.delete", "infra.destructive", "dns.modify",
    "finance.transaction", "contracts.send", "messaging.mass", "credentials.change", "security.policy_change",
    "content.publish",
})

CRON_RE = re.compile(r"^(\S+\s+){4}\S+$")


class ToolGrant(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    tool: str = Field(pattern=r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$")
    access: Literal["read", "write", "execute"]
    requires_approval: bool = False

    @model_validator(mode="after")
    def _approval_enforced(self) -> "ToolGrant":
        if self.tool in APPROVAL_REQUIRED_TOOLS and not self.requires_approval:
            raise ValueError(f"tool {self.tool!r} must set requires_approval: true")
        return self


class Limits(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    daily_runs: int = Field(ge=0, le=10_000)
    daily_budget_usd: float = Field(ge=0, le=1_000)
    monthly_budget_usd: float = Field(ge=0, le=20_000)

    @model_validator(mode="after")
    def _monthly_covers_daily(self) -> "Limits":
        if self.monthly_budget_usd < self.daily_budget_usd:
            raise ValueError("monthly_budget_usd must be >= daily_budget_usd")
        return self


class TelegramConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    token_env: str = Field(pattern=r"^TELEGRAM_BOT_TOKEN_[A-Z]+$")
    secret_env: str = Field(pattern=r"^TELEGRAM_WEBHOOK_SECRET_[A-Z]+$")


class Schedule(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    name: str = Field(pattern=r"^[a-z][a-z0-9_]{2,63}$")
    cron: str
    prompt: str = Field(min_length=10)

    @field_validator("cron")
    @classmethod
    def _cron_shape(cls, v: str) -> str:
        if not CRON_RE.match(v):
            raise ValueError(f"invalid 5-field cron expression: {v!r}")
        return v


class AgentDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    code: str = Field(pattern=r"^AG\d{2}$")
    slug: str
    name: str
    position: str
    summary: str
    model_tier: Literal["lightweight", "default", "strong"]
    can_delegate: bool = False
    delegate_to: tuple[str, ...] = ()
    limits: Limits
    telegram: TelegramConfig
    hermes_toolsets: tuple[str, ...] = ()
    tools: tuple[ToolGrant, ...]
    outputs: tuple[str, ...] = ()
    schedules: tuple[Schedule, ...] = ()

    @field_validator("slug")
    @classmethod
    def _known_slug(cls, v: str) -> str:
        if v not in AGENT_SLUGS:
            raise ValueError(f"unknown agent slug {v!r}")
        return v

    @field_validator("hermes_toolsets")
    @classmethod
    def _allowed_toolsets(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        bad = set(v) - ALLOWED_HERMES_TOOLSETS
        if bad:
            raise ValueError(f"toolsets not allowed: {sorted(bad)}")
        return v

    @model_validator(mode="after")
    def _consistency(self) -> "AgentDefinition":
        if self.telegram.token_env != f"TELEGRAM_BOT_TOKEN_{self.slug.upper()}":
            raise ValueError("telegram.token_env must match the agent slug")
        if self.telegram.secret_env != f"TELEGRAM_WEBHOOK_SECRET_{self.slug.upper()}":
            raise ValueError("telegram.secret_env must match the agent slug")
        if self.delegate_to and not self.can_delegate:
            raise ValueError("delegate_to set but can_delegate is false")
        if self.slug in self.delegate_to:
            raise ValueError("an agent cannot delegate to itself")
        workspace = set(self.hermes_toolsets) & WORKSPACE_TOOLSETS
        if workspace and self.slug != "atlas":
            raise ValueError(f"only atlas may receive workspace toolsets {sorted(workspace)}")
        keys = [(t.tool, t.access) for t in self.tools]
        if len(keys) != len(set(keys)):
            raise ValueError("duplicate tool grants")
        return self

    def allows(self, tool: str, access: str) -> ToolGrant | None:
        for grant in self.tools:
            if grant.tool == tool and grant.access == access:
                return grant
        return None


class RegistryError(ValueError):
    pass


def load_definitions(agents_dir: Path) -> dict[str, AgentDefinition]:
    """Load and cross-validate all ten definitions. Raises RegistryError with every problem found."""
    defs: dict[str, AgentDefinition] = {}
    errors: list[str] = []
    for path in sorted((agents_dir / "definitions").glob("*.yaml")):
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
            d = AgentDefinition.model_validate(data)
            if d.slug != path.stem:
                raise ValueError(f"file name {path.name} does not match slug {d.slug}")
            if not (agents_dir / "prompts" / f"{d.slug}.md").is_file():
                raise ValueError(f"missing prompt file prompts/{d.slug}.md")
            defs[d.slug] = d
        except Exception as exc:  # collect all errors, report together
            errors.append(f"{path.name}: {exc}")
    missing = set(AGENT_SLUGS) - set(defs)
    if missing:
        errors.append(f"missing agent definitions: {sorted(missing)}")
    codes = [d.code for d in defs.values()]
    if len(codes) != len(set(codes)):
        errors.append("duplicate agent codes")
    for d in defs.values():
        for target in d.delegate_to:
            if target not in defs and target in AGENT_SLUGS:
                errors.append(f"{d.slug}: delegate target {target} not loaded")
    if errors:
        raise RegistryError("; ".join(errors))
    return defs


def compose_system_prompt(agents_dir: Path, slug: str, override: str | None = None) -> str:
    shared = (agents_dir / "prompts" / "_shared.md").read_text(encoding="utf-8")
    own = override if override else (agents_dir / "prompts" / f"{slug}.md").read_text(encoding="utf-8")
    return f"{own.strip()}\n\n{shared.strip()}\n"
