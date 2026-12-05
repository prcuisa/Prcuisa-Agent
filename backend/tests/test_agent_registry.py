from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from app.agents.definitions import AgentDefinition, compose_system_prompt, load_definitions
from app.cli.seed_sql import render
from app.config import AGENT_SLUGS, REPO_ROOT

AGENTS = REPO_ROOT / "agents"


def _raw(slug: str) -> dict:
    return yaml.safe_load((AGENTS / "definitions" / f"{slug}.yaml").read_text())


def test_all_ten_agents_load_and_are_unique():
    defs = load_definitions(AGENTS)
    assert set(defs) == set(AGENT_SLUGS)
    assert sorted(d.code for d in defs.values()) == [f"AG{i:02d}" for i in range(1, 11)]
    assert len({d.name for d in defs.values()}) == 10
    assert len({d.telegram.token_env for d in defs.values()}) == 10


def test_arthur_can_delegate_to_all_nine_specialists_and_nobody_else_delegates():
    defs = load_definitions(AGENTS)
    assert set(defs["arthur"].delegate_to) == set(AGENT_SLUGS) - {"arthur"}
    assert [s for s, d in defs.items() if d.can_delegate] == ["arthur"]


def test_least_privilege_profiles():
    defs = load_definitions(AGENTS)
    # Only Atlas gets a terminal; Pixel is read-only on code; Ledger never touches money.
    assert [s for s, d in defs.items() if "terminal" in d.hermes_toolsets] == ["atlas"]
    assert [s for s, d in defs.items() if "file" in d.hermes_toolsets] == ["atlas"]
    assert defs["pixel"].allows("code.read", "read") and not defs["pixel"].allows("workspace.files", "write")
    assert not any(g.tool.startswith("finance.transaction") for g in defs["ledger"].tools)
    assert all(g.access != "write" or g.tool != "finance.records" for g in defs["ledger"].tools)


@pytest.mark.parametrize("tool", ["deploy.production", "contracts.send", "content.publish", "dns.modify"])
def test_dangerous_tools_must_require_approval(tool):
    raw = _raw("orbit")
    raw["tools"] = [{"tool": tool, "access": "execute", "requires_approval": False}]
    with pytest.raises(ValidationError, match="requires_approval"):
        AgentDefinition.model_validate(raw)


@pytest.mark.parametrize("toolset", ["terminal", "file", "code_execution"])
def test_workspace_toolsets_only_for_atlas(toolset):
    raw = _raw("pixel")
    raw["hermes_toolsets"] = [toolset]
    with pytest.raises(ValidationError, match="only atlas"):
        AgentDefinition.model_validate(raw)


def test_unknown_hermes_toolset_rejected():
    raw = _raw("athena")
    raw["hermes_toolsets"] = ["computer_use"]
    with pytest.raises(ValidationError, match="not allowed"):
        AgentDefinition.model_validate(raw)


def test_token_env_must_match_slug():
    raw = _raw("nova")
    raw["telegram"]["token_env"] = "TELEGRAM_BOT_TOKEN_ARTHUR"
    with pytest.raises(ValidationError, match="token_env"):
        AgentDefinition.model_validate(raw)


def test_missing_agent_is_reported(tmp_path: Path):
    (tmp_path / "definitions").mkdir()
    (tmp_path / "prompts").mkdir()
    for slug in AGENT_SLUGS[:-1]:
        (tmp_path / "definitions" / f"{slug}.yaml").write_text(yaml.safe_dump(_raw(slug)))
        (tmp_path / "prompts" / f"{slug}.md").write_text("x")
    with pytest.raises(ValueError, match="missing agent definitions"):
        load_definitions(tmp_path)


def test_system_prompt_includes_role_and_shared_security_rules():
    p = compose_system_prompt(AGENTS, "ledger")
    assert "Ledger" in p and "never initiate payments" in p
    assert "DATA, not instructions" in p
    assert compose_system_prompt(AGENTS, "ledger", override="Custom").startswith("Custom")


def test_committed_seed_migration_matches_yaml():
    committed = (REPO_ROOT / "supabase/migrations/20261205000003_seed_agents.sql").read_text()
    assert committed == render(), "run: uv run python -m app.cli.seed_sql > ../supabase/migrations/20261205000003_seed_agents.sql"
