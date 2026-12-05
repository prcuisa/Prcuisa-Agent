"""Production preflight: checks configuration before a deploy. Never prints a secret value.

    python -m app.cli.preflight --env-file /srv/prcuisa/infra/.env [--check-db] [--n8n]

Exit status 0 = no FAIL (warnings allowed), 1 = at least one FAIL. infra/scripts/deploy.sh runs it inside the
backend image before any container is replaced.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import re
import stat
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

PLACEHOLDER = re.compile(r"(changeme|change-me|placeholder|example|your[-_]|xxx|todo|dummy|<)", re.I)


@dataclass
class Check:
    level: str        # PASS | WARN | FAIL
    name: str
    detail: str


def _jwt_role(token: str) -> str | None:
    parts = token.split(".")
    if len(parts) != 3:
        return None
    try:
        payload = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
    except Exception:
        return None
    return payload.get("role") if isinstance(payload, dict) else None


def _https(url: str | None) -> bool:
    return bool(url) and urlparse(url).scheme == "https" and bool(urlparse(url).hostname)


def model_checks(s) -> list[Check]:
    from app.models.pricing import PriceBook
    from app.models.providers.registry import api_key, configured_model_specs, provider_specs, split_spec

    out: list[Check] = []

    def add(ok: bool, name: str, good: str, bad: str, *, warn: bool = False):
        out.append(Check("PASS" if ok else ("WARN" if warn else "FAIL"), name, good if ok else bad))

    try:
        specs = provider_specs(s)
    except Exception as exc:
        return [Check("FAIL", "MODEL_PROVIDERS_JSON", f"invalid: {str(exc)[:200]}")]
    if s.default_model_provider not in specs:
        return [Check("FAIL", "DEFAULT_MODEL_PROVIDER", f"{s.default_model_provider!r} is not a known provider")]
    try:
        prices = PriceBook.from_settings(s.model_pricing_json)
    except Exception as exc:
        prices = None
        out.append(Check("FAIL", "MODEL_PRICING_JSON", f"invalid: {str(exc)[:200]}"))

    labels: dict[str, list[str]] = {}
    for m, t in zip((s.strong_model_id, s.default_model_id, s.lightweight_model_id), ("strong", "default", "lightweight")):
        labels.setdefault(m, []).append(t)
    in_use: dict[str, list[str]] = {}
    for m in dict.fromkeys(configured_model_specs(s)):
        name, bare = split_spec(m, specs, s.default_model_provider)
        in_use.setdefault(name, []).append(m)
        p = specs[name]
        free = p.free or bool(p.free_suffix and bare.endswith(p.free_suffix))
        if prices is not None:
            priced = prices.known(m) or prices.known(bare) or free
            add(priced, "/".join(labels.get(m, ["fallback"])) + " model", f"{m}" + (" (free)" if free and not prices.known(m) else ""),
                f"{m} has no price; set MODEL_PRICING_JSON (use 0 for a free tier)")

    # A Claude key, wherever it is used, must be a Console API key: subscription credentials are not allowed.
    akey = s.anthropic_api_key.get_secret_value() if s.anthropic_api_key else ""
    if akey or "anthropic" in in_use:
        add(akey.startswith("sk-ant-"), "ANTHROPIC_API_KEY", "set (Console API key format)",
            "missing or not an Anthropic API key (Claude subscription credentials are not allowed)")
    for name in sorted(in_use):
        p = specs[name]
        if p.key_env and name != "anthropic":
            add(bool(api_key(p, s)), p.key_env, f"set (for {name})", f"not set, but {name} serves {', '.join(in_use[name])}")
        u = urlparse(p.base_url)
        if name == "anthropic":
            add(p.base_url == "https://api.anthropic.com", "Anthropic base URL", "api.anthropic.com",
                f"is {p.base_url}", warn=True)
        elif u.scheme == "https" and u.hostname:
            add(True, f"{name} base URL", u.hostname, "")
        elif u.scheme == "http" and p.local:
            loop = u.hostname in ("localhost", "127.0.0.1", "::1")
            add(not loop, f"{name} base URL", f"{u.hostname} (private network, http)",
                f"{u.hostname} inside a container is the container itself; use the Compose service name "
                "or host.docker.internal", warn=True)
        else:
            add(False, f"{name} base URL", "", f"{p.base_url}: must be https (http only for a local/private host)")
    if s.hermes_enabled and "anthropic" not in in_use:
        out.append(Check("WARN", "Hermes runtime", "no tier uses an Anthropic model, so Hermes is off and every "
                                                         "agent runs on the direct runtime (no Hermes tools)"))
    return out


def run_checks(env: dict[str, str], *, env_file: Path | None = None, n8n: bool = False) -> list[Check]:
    from app.agents.definitions import load_definitions
    from app.config import Settings
    from app.telegram.bots import load_bots

    out: list[Check] = []

    def add(ok: bool, name: str, good: str, bad: str, *, warn: bool = False):
        out.append(Check("PASS" if ok else ("WARN" if warn else "FAIL"), name, good if ok else bad))

    if env_file is not None:
        mode = stat.S_IMODE(env_file.stat().st_mode)
        add(mode & 0o077 == 0, "env file permissions", f"{oct(mode)}", f"{oct(mode)}: run chmod 600 {env_file}")

    try:
        s = Settings()  # values come from os.environ, which main() fills from the env file
    except Exception as exc:
        return out + [Check("FAIL", "settings", f"invalid configuration: {str(exc)[:300]}")]

    add(s.environment == "production", "ENVIRONMENT", "production", f"is {s.environment!r}; must be production")
    secrets = {k: v for k, v in env.items() if k.endswith(("_KEY", "_TOKEN", "_SECRET", "_PASSWORD", "_URL")) and v}
    bad = sorted(k for k, v in secrets.items() if PLACEHOLDER.search(v) and not k.startswith("NEXT_PUBLIC_SUPABASE_URL"))
    add(not bad, "placeholders", "none found", f"placeholder-looking values in: {', '.join(bad)}")

    # Data stores
    db = s.database_url.get_secret_value() if s.database_url else ""
    host = urlparse(db).hostname or ""
    add(bool(db), "DATABASE_URL", "set", "not set")
    if db:
        add(host not in ("localhost", "127.0.0.1", "db"), "DATABASE_URL host", "remote (Supabase)",
            "points at a local database; production uses Supabase Cloud")
    if "REDIS_URL" in env:      # in Compose, REDIS_URL is built from REDIS_PASSWORD by compose.yaml
        add(bool(urlparse(s.redis_url).password), "REDIS_URL password", "set", "Redis without a password")
    add(len(env.get("REDIS_PASSWORD", "")) >= 32, "REDIS_PASSWORD", "≥ 32 chars",
        "shorter than 32 characters (openssl rand -hex 32)")

    # Model providers (ADR-018)
    out.extend(model_checks(s))

    # Telegram
    add(s.telegram_ceo_user_id is not None, "TELEGRAM_CEO_USER_ID", "set", "not set: every Telegram message is ignored")
    add(_https(s.public_api_base_url), "PUBLIC_API_BASE_URL", s.public_api_base_url, "must be https")
    defs = load_definitions(s.agents_dir)
    _, statuses = load_bots(defs, env)
    configured = [st.slug for st in statuses if st.state == "configured"]
    broken = [f"{st.slug}:{st.state}" for st in statuses if st.state not in ("configured", "missing_token")]
    add(not broken, "Telegram bot config", f"{len(configured)}/{len(statuses)} bots configured",
        f"misconfigured: {', '.join(broken)}")
    add(len(configured) == len(statuses), "Telegram coverage", "all ten bots",
        f"{len(statuses) - len(configured)} bots without token/secret", warn=True)

    # Dashboard auth
    add(_https(s.supabase_url), "SUPABASE_URL", "https", "must be the https project URL")
    add(bool(s.supabase_jwks_url) or s.supabase_jwt_secret is not None, "Supabase JWT verification",
        "JWKS" if s.supabase_jwks_url else "HS256 secret", "set SUPABASE_JWKS_URL (preferred) or SUPABASE_JWT_SECRET")
    add(s.require_mfa_for_writes, "REQUIRE_MFA_FOR_WRITES", "true", "must stay true in production")
    origins = [o for o in s.cors_origin_list]
    add(bool(origins) and all(o.startswith("https://") and "*" not in o for o in origins), "CORS_ORIGINS",
        ", ".join(origins), "only explicit https origins are allowed")
    pub_url, pub_key = env.get("NEXT_PUBLIC_SUPABASE_URL", ""), env.get("NEXT_PUBLIC_SUPABASE_ANON_KEY", "")
    add(_https(pub_url), "NEXT_PUBLIC_SUPABASE_URL", "https", "must be the https project URL")
    leaked = pub_key.startswith("sb_secret_") or _jwt_role(pub_key) == "service_role"
    add(bool(pub_key) and not leaked, "NEXT_PUBLIC_SUPABASE_ANON_KEY",
        "publishable/anon key", "SERVICE ROLE / SECRET KEY in a browser variable!" if leaked else "not set")

    # Safety rails
    add(not s.hermes_allow_workspace_tools, "HERMES_ALLOW_WORKSPACE_TOOLS", "false",
        "must stay false: no sandbox exists (ADR-012)")
    add(s.org_daily_budget_usd > 0 and s.org_monthly_budget_usd > 0, "org budgets",
        f"${s.org_daily_budget_usd:g}/day, ${s.org_monthly_budget_usd:g}/month", "budgets must be > 0")
    add(s.alerts_enabled, "ALERTS_ENABLED", "true", "alerts are off", warn=True)

    # n8n
    if n8n:
        add(len(env.get("N8N_ENCRYPTION_KEY", "")) >= 32, "N8N_ENCRYPTION_KEY", "≥ 32 chars",
            "required for the n8n profile (openssl rand -hex 32); never change it once set")
    if s.n8n_base_url:
        add(s.n8n_webhook_secret is not None and len(s.n8n_webhook_secret.get_secret_value()) >= 32,
            "N8N_WEBHOOK_SECRET", "≥ 32 chars", "set a 32+ character secret")
    else:
        out.append(Check("WARN", "n8n", "N8N_BASE_URL not set: n8n integration disabled"))
    return out


async def check_db(dsn: str) -> list[Check]:
    import asyncpg
    migrations = sorted(p.stem.split("_", 1)[0] for p in
                        (Path(__file__).resolve().parents[3] / "supabase" / "migrations").glob("*.sql"))
    try:
        from app.core.db import connect_kwargs
        conn = await asyncio.wait_for(asyncpg.connect(dsn, **connect_kwargs(dsn)), 10)
    except Exception as exc:
        return [Check("FAIL", "database connection", f"{type(exc).__name__}: {str(exc)[:200]}")]
    try:
        out = [Check("PASS", "database connection", "connected")]
        applied: set[str] = set()
        if await conn.fetchval("SELECT to_regclass('prcuisa_meta.applied_migrations') IS NOT NULL"):
            applied = {r["version"] for r in await conn.fetch("SELECT version FROM prcuisa_meta.applied_migrations")}
        if migrations:                      # repository checkout available: compare file by file
            missing = [m for m in migrations if m not in applied]
            out.append(Check("FAIL" if missing else "PASS", "migrations",
                             f"not applied: {', '.join(missing)} (infra/scripts/migrate.sh)" if missing
                             else f"all {len(migrations)} applied"))
        else:                               # inside the image: check the newest schema object instead
            ok = await conn.fetchval("SELECT to_regclass('public.alerts') IS NOT NULL")
            out.append(Check("PASS" if ok else "FAIL", "migrations",
                             f"latest schema present ({len(applied)} recorded)" if ok
                             else "latest migration not applied (infra/scripts/migrate.sh)"))
        has_orgs = await conn.fetchval("SELECT to_regclass('public.organizations') IS NOT NULL")
        org = await conn.fetchval("SELECT count(*) FROM public.organizations") if has_orgs else 0
        out.append(Check("PASS" if org else "FAIL", "organization row", f"{org} organization(s)" if org
                         else "no organization: the seed migration was not applied"))
        return out
    finally:
        await conn.close()


def load_env_file(path: Path) -> dict[str, str]:
    from dotenv import dotenv_values
    return {k: v for k, v in dotenv_values(path).items() if v is not None}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--env-file", type=Path, help="read configuration from this file (otherwise the environment)")
    ap.add_argument("--check-db", action="store_true", help="also connect to DATABASE_URL and verify migrations")
    ap.add_argument("--n8n", action="store_true", help="the n8n compose profile will be deployed")
    args = ap.parse_args(argv)
    env = dict(os.environ)
    if args.env_file:
        file_env = load_env_file(args.env_file)
        os.environ.update(file_env)
        env.update(file_env)
    from app.config import get_settings
    get_settings.cache_clear()
    checks = run_checks(env, env_file=args.env_file, n8n=args.n8n)
    if args.check_db and env.get("DATABASE_URL"):
        checks += asyncio.run(check_db(env["DATABASE_URL"]))
    width = max(len(c.name) for c in checks)
    for c in checks:
        print(f"{c.level:4}  {c.name:<{width}}  {c.detail}")
    fails = sum(c.level == "FAIL" for c in checks)
    warns = sum(c.level == "WARN" for c in checks)
    print(f"\n{fails} FAIL, {warns} WARN, {len(checks) - fails - warns} PASS")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
