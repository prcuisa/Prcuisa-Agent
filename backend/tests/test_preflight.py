"""Production preflight: passes a complete production configuration, fails on each dangerous setting, and never
prints a secret value. All values below are generated test strings, not real credentials."""
import base64
import json
import os
import secrets

import pytest

from app.agents.definitions import load_definitions
from app.cli import preflight
from app.config import REPO_ROOT, get_settings

DEFS = load_definitions(REPO_ROOT / "agents")


def rnd(n=40):
    return secrets.token_hex(n // 2)


def jwt(role):
    enc = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")  # noqa: E731
    return f"{enc({'alg': 'HS256'})}.{enc({'role': role, 'iss': 'supabase'})}.{rnd(20)}"


def good_env() -> dict[str, str]:
    env = {
        "ENVIRONMENT": "production", "DATABASE_URL": f"postgresql://postgres.abc:{rnd()}@aws-0-ap-southeast-1.pooler.supabase.com:6543/postgres",
        "REDIS_PASSWORD": rnd(64), "ANTHROPIC_API_KEY": "sk-ant-api03-" + rnd(60),
        "TELEGRAM_CEO_USER_ID": "123456789", "PUBLIC_API_BASE_URL": "https://api.prcuisa.com",
        "SUPABASE_URL": "https://abcdefgh.supabase.co",
        "SUPABASE_JWKS_URL": "https://abcdefgh.supabase.co/auth/v1/.well-known/jwks.json",
        "CORS_ORIGINS": "https://agents.prcuisa.com", "NEXT_PUBLIC_SUPABASE_URL": "https://abcdefgh.supabase.co",
        "NEXT_PUBLIC_SUPABASE_ANON_KEY": jwt("anon"), "N8N_BASE_URL": "http://n8n:5678", "N8N_WEBHOOK_SECRET": rnd(64),
        "N8N_ENCRYPTION_KEY": rnd(64),
    }
    for i, (slug, d) in enumerate(sorted(DEFS.items())):
        env[d.telegram.token_env] = f"{8000000000 + i}:AA{rnd(34)}"
        env[d.telegram.secret_env] = rnd(64)
    return env


@pytest.fixture
def run(tmp_path, capsys, monkeypatch):
    saved = dict(os.environ)
    for k in list(os.environ):
        if k.startswith(("TELEGRAM_", "SUPABASE_", "NEXT_PUBLIC_", "N8N_", "ANTHROPIC_", "DATABASE_", "REDIS_",
                         "HERMES_", "CORS_", "ENVIRONMENT", "REQUIRE_MFA", "PUBLIC_API")):
            monkeypatch.delenv(k)

    def go(env: dict[str, str], mode=0o600, extra=()):
        f = tmp_path / ".env"
        f.write_text("".join(f"{k}={v}\n" for k, v in env.items()))
        f.chmod(mode)
        try:
            code = preflight.main(["--env-file", str(f), *extra])
        finally:
            os.environ.clear()
            os.environ.update(saved)
            get_settings.cache_clear()
        out = capsys.readouterr().out
        for k, v in env.items():                       # no value (secret or not) is ever echoed
            if len(v) >= 16 and not v.startswith("https://"):
                assert v not in out, k
        return code, {line.split()[1] if len(line.split()) > 1 else "": line for line in out.splitlines()}, out
    return go


def test_complete_production_config_passes(run):
    code, _, out = run(good_env(), extra=["--n8n"])
    assert code == 0, out
    assert "0 FAIL" in out


@pytest.mark.parametrize("change, expect", [
    ({"ENVIRONMENT": "development"}, "ENVIRONMENT"),
    ({"NEXT_PUBLIC_SUPABASE_ANON_KEY": None}, "SERVICE ROLE"),
    ({"HERMES_ALLOW_WORKSPACE_TOOLS": "true"}, "HERMES_ALLOW_WORKSPACE_TOOLS"),
    ({"REQUIRE_MFA_FOR_WRITES": "false"}, "REQUIRE_MFA_FOR_WRITES"),
    ({"ANTHROPIC_API_KEY": "not-a-console-key-0000000000"}, "ANTHROPIC_API_KEY"),
    ({"CORS_ORIGINS": "https://agents.prcuisa.com,http://evil.test"}, "CORS_ORIGINS"),
    ({"DATABASE_URL": "postgresql://postgres:pw@localhost:5432/postgres"}, "DATABASE_URL host"),
    ({"REDIS_PASSWORD": "short"}, "REDIS_PASSWORD"),
    ({"TELEGRAM_BOT_TOKEN_NOVA": "garbage"}, "Telegram bot config"),
    ({"SUPABASE_JWKS_URL": ""}, "Supabase JWT verification"),
    ({"ANTHROPIC_API_KEY": "sk-ant-changeme-0000000000"}, "placeholders"),
])
def test_dangerous_settings_fail(run, change, expect):
    env = good_env()
    for k, v in change.items():
        env[k] = jwt("service_role") if v is None else v
    code, _, out = run(env)
    assert code == 1
    assert any(line.startswith("FAIL") and expect in line for line in out.splitlines()), out


def test_secret_key_format_and_file_permissions_fail(run):
    env = good_env()
    env["NEXT_PUBLIC_SUPABASE_ANON_KEY"] = "sb_secret_" + rnd(40)
    code, _, out = run(env, mode=0o644)
    assert code == 1
    assert "SERVICE ROLE" in out and "chmod 600" in out


def test_missing_bots_only_warn_and_n8n_key_is_required_for_the_profile(run):
    env = good_env()
    del env["TELEGRAM_BOT_TOKEN_PIXEL"]
    del env["N8N_ENCRYPTION_KEY"]
    code, _, out = run(env)
    assert code == 0 and "WARN  Telegram coverage" in out          # a bot without a token is not fatal
    code, _, out = run(env, extra=["--n8n"])
    assert code == 1 and "FAIL  N8N_ENCRYPTION_KEY" in out


async def test_check_db_reports_missing_and_applied_migrations(migrated_db):
    import asyncpg
    from app.cli.preflight import check_db
    res = {c.name: c for c in await check_db(migrated_db)}
    # conftest applies migrations directly (no prcuisa_meta records): every file is reported as not applied
    assert res["migrations"].level == "FAIL" and "migrate.sh" in res["migrations"].detail
    assert res["organization row"].level == "PASS"
    c = await asyncpg.connect(migrated_db)
    await c.execute("CREATE SCHEMA prcuisa_meta; CREATE TABLE prcuisa_meta.applied_migrations (version text PRIMARY KEY)")
    for f in sorted((REPO_ROOT / "supabase/migrations").glob("*.sql")):
        await c.execute("INSERT INTO prcuisa_meta.applied_migrations VALUES ($1)", f.stem.split("_", 1)[0])
    await c.close()
    res = {c.name: c for c in await check_db(migrated_db)}
    assert res["migrations"].level == "PASS" and res["database connection"].level == "PASS"
    bad = await check_db("postgresql://nobody:x@127.0.0.1:1/none")
    assert bad[0].level == "FAIL" and "x@" not in bad[0].detail


def test_transaction_pooler_disables_the_statement_cache():
    from app.core.db import connect_kwargs
    assert connect_kwargs("postgresql://u:p@aws-0-ap-southeast-1.pooler.supabase.com:6543/postgres") == {"statement_cache_size": 0}
    assert connect_kwargs("postgresql://u:p@aws-0-ap-southeast-1.pooler.supabase.com:5432/postgres") == {}
    assert connect_kwargs("postgresql://postgres@localhost/postgres?host=/tmp") == {}
