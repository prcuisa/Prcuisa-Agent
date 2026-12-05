"""Validation of the structured outputs the engine accepts from agents."""
import json

import pytest

from app.orchestration.schemas import WORK_SCHEMA, OutputInvalid, parse_plan, parse_work, plan_schema

TEAM = ("athena", "nova", "ledger")


def p(**kw):
    base = {"mode": "delegate", "reply": "ok", "subtasks": [], "remember": []}
    base.update(kw)
    return json.dumps(base)


def s(key, agent="athena", deps=()):
    return {"key": key, "agent": agent, "title": "T", "instructions": "I", "expected_output": "E",
            "depends_on": list(deps), "priority": "normal"}


def test_valid_plans():
    assert parse_plan(p(mode="answer", reply="hi"), TEAM).mode == "answer"
    plan = parse_plan(p(subtasks=[s("a"), s("b", "nova", ["a"])]), TEAM)
    assert [x.key for x in plan.subtasks] == ["a", "b"]
    assert parse_plan("```json\n" + p(mode="answer") + "\n```", TEAM).mode == "answer"


@pytest.mark.parametrize("text,msg", [
    ("not json", "invalid Plan"),
    (p(mode="answer", subtasks=[s("a")]), "must not include subtasks"),
    (p(subtasks=[]), "1-6 subtasks"),
    (p(subtasks=[s(f"k{i}") for i in range(7)]), "1-6 subtasks"),
    (p(subtasks=[s("a"), s("a")]), "unique"),
    (p(subtasks=[s("a", deps=["zz"])]), "unknown keys"),
    (p(subtasks=[s("a", deps=["a"])]), "itself"),
    (p(subtasks=[s("a", deps=["b"]), s("b", deps=["c"]), s("c", deps=["a"])]), "cycle"),
    (p(subtasks=[s("a", "arthur")]), "outside the allowed team"),
    (p(subtasks=[s("Bad Key!")]), "invalid Plan"),
    (p(mode="answer", extra=1), "invalid Plan"),
])
def test_invalid_plans(text, msg):
    with pytest.raises(OutputInvalid, match=msg):
        parse_plan(text, TEAM)


def test_work_result_and_clamping():
    w = parse_work(json.dumps({"status": "done", "output": "x", "blocker": "", "approval_requests": [],
                               "remember": [{"type": "fact", "content": "c", "importance": 99, "scope": "agent"}]}))
    assert w.remember[0].importance == 5
    with pytest.raises(OutputInvalid):
        parse_work(json.dumps({"status": "finished", "output": "x", "blocker": "", "remember": [],
                               "approval_requests": []}))
    with pytest.raises(OutputInvalid):
        parse_work(json.dumps({"status": "done", "output": "x", "blocker": "", "remember": [],
                               "approval_requests": [{"action_type": "DROP TABLE", "summary": "s", "details": "",
                                                      "risk_level": "low", "estimated_cost_usd": None}]}))


def test_json_schemas_are_strict():
    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == "object":
                assert node["additionalProperties"] is False and set(node["required"]) == set(node["properties"])
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk(plan_schema(TEAM))
    walk(WORK_SCHEMA)
    assert plan_schema(TEAM)["properties"]["subtasks"]["items"]["properties"]["agent"]["enum"] == list(TEAM)
