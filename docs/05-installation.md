# Installation guide (development and verification)

This sets up a workstation or CI runner to develop, test and run the whole stack locally. Nothing here touches
production services. For the VPS, see [06-production-deployment.md](06-production-deployment.md).

## Requirements

| Tool | Version used and tested |
|---|---|
| Python | 3.13 (backend image: `python:3.13.11-slim-bookworm`) |
| uv | 0.11.x (`backend/uv.lock` is authoritative) |
| Node.js / npm | 22.x (dashboard image: `node:22.23.5-alpine`) |
| PostgreSQL | 16 (tests and the local stack); `psql` 15+ for the migration script |
| Redis | 7.x |
| Docker Engine + Compose v2 | any current release |

## 1. Clone and install

```bash
git clone <repository> prcuisa-workforce && cd prcuisa-workforce
(cd backend && uv sync --extra hermes)          # backend + Hermes runtime, pinned by uv.lock
(cd dashboard && npm ci)                         # dashboard, pinned by package-lock.json
```

## 2. Test services (throw-away, local only)

The backend tests create and drop their own databases. They need a Postgres **superuser** DSN and Redis on
port 6390. Never point these at real services.

```bash
# Postgres 16 on :54329 (socket in /tmp), Redis on :6390
initdb -D /var/lib/prcuisa-pgtest -U postgres && pg_ctl -D /var/lib/prcuisa-pgtest -o "-p 54329 -k /tmp" start
redis-server --port 6390 --daemonize yes --save ""
export TEST_DATABASE_ADMIN_URL='postgresql://postgres@localhost:54329/postgres?host=/tmp'   # the default
```

## 3. Run the checks

```bash
cd backend
uv run ruff check app tests
uv run pytest -q                    # unit, DB/RLS, security, orchestration, critical scenario, backup/restore

cd ../dashboard
npm run typecheck && npm run lint && npx next build
npm run e2e                         # Playwright: seeds prcuisa_e2e, fake Supabase Auth, backend :8100, studio :3100
```

The suite needs no API key and no bot token. The model is scripted and Telegram is a local fake. To check the
real Claude API once a key exists, run `uv run python -m app.cli.live_check` (it costs a few cents).

## 4. Run the whole stack locally

```bash
infra/scripts/deploy.sh local                  # builds images, starts api, worker, dashboard, redis, db, nginx
# or, with images already built:  infra/scripts/deploy.sh local --version <tag> --no-build
curl -s localhost:8080/health/summary          # http://localhost:8080/ is the studio (redirects to /login)
```

The local overlay (`infra/compose.local.yaml`) adds a throw-away Postgres with the Supabase auth shim and all
migrations, and plain-HTTP nginx on :8080. Without an API key and bot tokens, the API reports `degraded` and the
worker idles by design. Signing in to the studio needs a real Supabase project (or the E2E suite's fake).

If you build behind a TLS-inspecting proxy, pass its CA as a BuildKit secret; it is never stored in the image:
`docker build --secret id=extra_ca,src=/path/ca.crt -f backend/Dockerfile .`

## Repository map

| Path | What |
|---|---|
| `agents/` | Ten agent definitions (YAML) and system prompts |
| `backend/app/` | FastAPI API, worker, orchestration, runtime adapters, Telegram, monitoring, CLIs |
| `dashboard/` | Next.js Agent Studio |
| `supabase/migrations/` | Schema, RLS, seed (applied in order; append-only) |
| `supabase/test/` | Local shim emulating Supabase auth and roles (tests only) |
| `infra/` | Compose files, nginx, deploy/migrate/backup/restore scripts, systemd units, `.env.example` |
| `docs/` | Assessment, ADRs, compatibility, roadmap, credentials, installation, deployment, runbook, hardening |
