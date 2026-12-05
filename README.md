# PRCUISA Labs — AI Workforce

Ten specialised AI employees, ten Telegram bots, one orchestrator and the **Agent Studio** dashboard.

> Status: **Phases 1–7 built and verified locally.** Nothing has been deployed: the VPS, Supabase project,
> Anthropic key and bot tokens do not exist yet (see `docs/04-credentials-checklist.md`). Production deployment
> needs the CEO's explicit authorization (`docs/06-production-deployment.md`).

## Model providers

Any provider, paid or free, can serve any tier: Claude (native), OpenAI, Gemini, Groq, OpenRouter (including
`:free` models), DeepSeek, Mistral, xAI, Together, Cerebras, local Ollama / LM Studio / vLLM, or any
OpenAI-compatible endpoint. Set `STRONG_MODEL_ID` / `DEFAULT_MODEL_ID` / `LIGHTWEIGHT_MODEL_ID` to
`provider:model`, add the key, and add a price for paid non-Claude models. See `infra/.env.example` and ADR-018.
Tool-using Hermes runs need a Claude tier. Other agents use the direct runtime.

## Layout
| Path | What |
|---|---|
| `backend/` | FastAPI API, orchestrator, workers, Hermes adapter, model router (Python 3.13, uv) |
| `dashboard/` | Agent Studio — Next.js 16 App Router, TypeScript, Tailwind v4, shadcn/ui |
| `agents/definitions/` | The ten agent definitions (YAML) — registry source of truth |
| `agents/prompts/` | Ten system prompts + shared company/security preamble |
| `supabase/migrations/` | Schema, RLS, generated seed of the ten agents |
| `infra/` | Docker Compose, Nginx, deploy/migrate/backup/restore scripts, systemd units, env template |
| `docs/` | Decisions and guides |

## Local development

Prerequisites: Python 3.13 + [uv](https://docs.astral.sh/uv/), Node 22, Docker, PostgreSQL 16 and Redis 7 (for tests).

```bash
# Backend
cd backend
uv sync --extra hermes
# Tests need a throw-away Postgres superuser DSN and Redis on :6390 (local/CI only):
export TEST_DATABASE_ADMIN_URL="postgresql://postgres@localhost:54329/postgres?host=/tmp"
redis-server --port 6390 --daemonize yes --save ""
uv run pytest
uv run ruff check app tests

# After editing agents/definitions/*.yaml, regenerate the seed migration (a test enforces this):
uv run python -m app.cli.seed_sql > ../supabase/migrations/20261205000003_seed_agents.sql

# Live check against the configured model providers (needs their keys; spends a few cents at most):
uv run python -m app.cli.live_check --yes            # one short call per tier and fallback
uv run python -m app.cli.live_check --yes --hermes   # plus one Hermes turn

# Telegram bots: read-only check, then register webhooks (needs tokens, secrets, PUBLIC_API_BASE_URL):
uv run python -m app.cli.telegram_setup --check
uv run python -m app.cli.telegram_setup --register --yes
uv run python -m app.cli.telegram_setup --check --record     # store status in agent_channels

# Worker (tasks + Telegram processing); in Compose it is the `worker` service
uv run python -m app.worker

# Full stack (API + worker + Agent Studio + Redis + local Postgres + Nginx on :8080)
cd ../infra
export REDIS_PASSWORD=$(openssl rand -hex 16)
docker compose -f compose.yaml -f compose.local.yaml up -d --build
curl localhost:8080/health          # API; http://localhost:8080/ is the studio (redirects to /login)

# Dashboard
cd ../dashboard
npm ci
npm run typecheck && npm run lint && npx next build
npm run dev      # http://localhost:3000 (needs NEXT_PUBLIC_SUPABASE_* to sign in, API_INTERNAL_URL for data)

# Dashboard end-to-end tests: seeds a throw-away local database (prcuisa_e2e), builds against a fake
# Supabase Auth server, starts the backend on :8100 and the dashboard on :3100, runs Playwright.
npm run e2e
```

If you build images behind a TLS-inspecting proxy, pass its CA as a BuildKit secret (never baked into the image):
`docker build --secret id=extra_ca,src=/path/ca.crt -f backend/Dockerfile .`

## Documentation

| Doc | |
|---|---|
| [00 Assessment](docs/00-assessment.md) · [01 ADRs](docs/01-architecture-decisions.md) · [02 Compatibility](docs/02-compatibility-report.md) | Architecture and decisions |
| [03 Roadmap](docs/03-roadmap.md) · [04 Credentials checklist](docs/04-credentials-checklist.md) | Progress, what is blocked |
| [05 Installation](docs/05-installation.md) | Development and local verification |
| [06 Production deployment](docs/06-production-deployment.md) · [08 VPS hardening](docs/08-vps-hardening.md) | Going live (needs CEO authorization) |
| [07 Operations runbook](docs/07-operations-runbook.md) | Alerts, incidents, restore, maintenance |

## Backup and restore

```bash
# Backup (from a trusted host with pg_dump/psql 16+). Writes public.dump, auth_users.dump, manifest.tsv, SHA256SUMS.
BACKUP_DATABASE_URL='postgresql://...:5432/postgres' BACKUP_DIR=/var/backups/prcuisa infra/scripts/backup.sh

# Restore into an EMPTY database only (a fresh Supabase project with the migrations NOT applied, or plain Postgres
# with supabase/test/00_supabase_auth_shim.sql). Verifies checksums, runs in one transaction, re-applies the
# original grants, then compares row counts with the manifest.
RESTORE_DATABASE_URL='postgresql://...' infra/scripts/restore.sh /var/backups/prcuisa/<timestamp> --yes --with-auth-users
```

The round trip is tested in `backend/tests/test_backup_restore.py`. Restoring into production is a destructive
operation and needs the CEO's explicit go-ahead.
