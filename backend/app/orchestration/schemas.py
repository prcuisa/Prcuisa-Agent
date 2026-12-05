"""Structured outputs the engine asks agents for, and their validation.

The JSON schemas go to the model as ``output_config.format`` (so the API constrains the shape). Limits that
JSON-schema structured outputs cannot express (lengths, counts, graph shape, who may be delegated to) are
enforced here in Pydantic, and anything that fails is a retryable task failure, never silently accepted."""
from __future__ import annotations

import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

MAX_SUBTASKS = 6
MEMORY_TYPES = ("fact", "decision", "outcome", "preference", "lesson")
RISK_LEVELS = ("low", "medium", "high", "critical")
PRIORITIES = ("low", "normal", "high", "critical")


class OutputInvalid(ValueError):
    """The model's structured output could not be parsed or broke a rule. Retryable."""


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class MemoryItem(_M):
    type: Literal[MEMORY_TYPES]  # type: ignore[valid-type]
    content: str = Field(min_length=1, max_length=2000)
    importance: int = 3
    scope: Literal["agent", "company"] = "agent"

    @field_validator("importance")
    @classmethod
    def _clamp(cls, v: int) -> int:
        return min(5, max(1, v))


class ApprovalItem(_M):
    action_type: str = Field(pattern=r"^[a-z_.]{3,64}$")
    summary: str = Field(min_length=1, max_length=1000)
    details: str = Field(default="", max_length=10_000)
    risk_level: Literal[RISK_LEVELS]  # type: ignore[valid-type]
    estimated_cost_usd: float | None = Field(default=None, ge=0)


class Subtask(_M):
    key: str = Field(pattern=r"^[a-z0-9_-]{1,32}$")
    agent: str
    title: str = Field(min_length=1, max_length=300)
    instructions: str = Field(min_length=1, max_length=8000)
    expected_output: str = Field(min_length=1, max_length=1000)
    depends_on: list[str] = Field(default_factory=list)
    priority: Literal[PRIORITIES] = "normal"  # type: ignore[valid-type]


class Plan(_M):
    mode: Literal["answer", "delegate"]
    reply: str = Field(min_length=1, max_length=8000)
    subtasks: list[Subtask] = Field(default_factory=list)
    remember: list[MemoryItem] = Field(default_factory=list, max_length=5)

    @model_validator(mode="after")
    def _shape(self) -> "Plan":
        if self.mode == "answer" and self.subtasks:
            raise ValueError("mode 'answer' must not include subtasks")
        if self.mode == "delegate" and not (1 <= len(self.subtasks) <= MAX_SUBTASKS):
            raise ValueError(f"mode 'delegate' needs 1-{MAX_SUBTASKS} subtasks")
        keys = [s.key for s in self.subtasks]
        if len(set(keys)) != len(keys):
            raise ValueError("subtask keys must be unique")
        for s in self.subtasks:
            unknown = set(s.depends_on) - set(keys)
            if unknown:
                raise ValueError(f"subtask {s.key} depends on unknown keys {sorted(unknown)}")
            if s.key in s.depends_on:
                raise ValueError(f"subtask {s.key} depends on itself")
        _check_acyclic({s.key: s.depends_on for s in self.subtasks})
        return self


class WorkResult(_M):
    status: Literal["done", "blocked"]
    output: str = Field(min_length=1, max_length=60_000)
    blocker: str = Field(default="", max_length=2000)
    remember: list[MemoryItem] = Field(default_factory=list, max_length=5)
    approval_requests: list[ApprovalItem] = Field(default_factory=list, max_length=3)


def _check_acyclic(graph: dict[str, list[str]]) -> None:
    state: dict[str, int] = {}

    def visit(n: str) -> None:
        if state.get(n) == 1:
            raise ValueError("subtask dependencies contain a cycle")
        if state.get(n) == 2:
            return
        state[n] = 1
        for d in graph[n]:
            visit(d)
        state[n] = 2

    for node in graph:
        visit(node)


def parse_plan(text: str, allowed_agents: tuple[str, ...]) -> Plan:
    plan = _parse(Plan, text)
    bad = sorted({s.agent for s in plan.subtasks} - set(allowed_agents))
    if bad:
        raise OutputInvalid(f"plan delegates to agents outside the allowed team: {bad}")
    return plan


def parse_work(text: str) -> WorkResult:
    return _parse(WorkResult, text)


def _parse(model, text: str):
    raw = text.strip()
    if raw.startswith("```"):                       # tolerate a fenced block
        raw = raw.strip("`").removeprefix("json").strip()
    try:
        return model.model_validate(json.loads(raw))
    except (json.JSONDecodeError, ValidationError, ValueError) as exc:
        raise OutputInvalid(f"invalid {model.__name__} output: {str(exc)[:500]}") from exc


# ---------------------------------------------------------------- JSON schemas sent to the model
_MEMORY_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "type": {"type": "string", "enum": list(MEMORY_TYPES)},
        "content": {"type": "string"},
        "importance": {"type": "integer"},
        "scope": {"type": "string", "enum": ["agent", "company"]},
    },
    "required": ["type", "content", "importance", "scope"],
}


def plan_schema(allowed_agents: tuple[str, ...]) -> dict:
    return {
        "type": "object", "additionalProperties": False,
        "properties": {
            "mode": {"type": "string", "enum": ["answer", "delegate"]},
            "reply": {"type": "string"},
            "subtasks": {"type": "array", "items": {
                "type": "object", "additionalProperties": False,
                "properties": {
                    "key": {"type": "string"},
                    "agent": {"type": "string", "enum": list(allowed_agents)},
                    "title": {"type": "string"},
                    "instructions": {"type": "string"},
                    "expected_output": {"type": "string"},
                    "depends_on": {"type": "array", "items": {"type": "string"}},
                    "priority": {"type": "string", "enum": list(PRIORITIES)},
                },
                "required": ["key", "agent", "title", "instructions", "expected_output", "depends_on", "priority"],
            }},
            "remember": {"type": "array", "items": _MEMORY_SCHEMA},
        },
        "required": ["mode", "reply", "subtasks", "remember"],
    }


WORK_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "status": {"type": "string", "enum": ["done", "blocked"]},
        "output": {"type": "string"},
        "blocker": {"type": "string"},
        "remember": {"type": "array", "items": _MEMORY_SCHEMA},
        "approval_requests": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "properties": {
                "action_type": {"type": "string"},
                "summary": {"type": "string"},
                "details": {"type": "string"},
                "risk_level": {"type": "string", "enum": list(RISK_LEVELS)},
                "estimated_cost_usd": {"type": ["number", "null"]},
            },
            "required": ["action_type", "summary", "details", "risk_level", "estimated_cost_usd"],
        }},
    },
    "required": ["status", "output", "blocker", "remember", "approval_requests"],
}
