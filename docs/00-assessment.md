# A. Repository & Environment Assessment

_Date: 2026-12-05. Every fact below came from a command run in the build environment._

## Repository
- The working directory (`/home/user`) was **empty and not a git repository**. No existing code, data or architecture
  had to be preserved, so the monorepo was created fresh at `prcuisa-workforce/` (`git init`, branch `main`).

## Build environment (cloud dev container, not the production VPS)
| Item | Found | Notes |
|---|---|---|
| OS | Ubuntu 24.04.5 LTS | Matches the production target |
| CPU / RAM / disk | 4 vCPU / 15 GiB / ~61 GB free | |
| Python | 3.13.18 | Hermes needs `>=3.11,<3.14` → OK |
| uv | 0.11.32 | Used for locking and venvs |
| Node / npm / pnpm | 22.23.5 / 10.9.9 / 10.28.0 | Dashboard toolchain |
| Docker Engine | 29.9.3 | Daemon was **not** running; started manually with `dockerd` (overlayfs) |
| PostgreSQL client + server | 16.15 | Used to test migrations and RLS locally |
| Redis | 7.0.15 | Used for local queue and tests |
| Supabase CLI | **not installed** | Migrations are tested against plain Postgres 16 with a Supabase `auth` shim (see ADR-007) |
| Hermes | **not installed** → installed `hermes-agent==0.19.0` from PyPI | See compatibility report |

## Credentials present
None of the application credentials exist in this environment (no Anthropic API key, Telegram tokens, Supabase
project, n8n, VPS). The container does have variables belonging to the Claude Code session itself
(`ANTHROPIC_BASE_URL`, `CLAUDE_CODE_*`). **These must never be used by the application.** Because the Anthropic
Python SDK reads `ANTHROPIC_BASE_URL` implicitly, the model router always passes `base_url` explicitly from
PRCUISA settings.

## Network
Outbound HTTPS goes through an egress proxy. PyPI and npm are reachable. The GitHub REST API answered 403 for
unauthenticated requests, so Hermes was inspected from its published PyPI wheel instead of the GitHub repository.

## Consequences
- Everything that does not need a real credential can be built and tested here: database schema and RLS, the
  orchestrator, approvals, memory, the Telegram webhook security layer (with recorded Telegram update payloads),
  the router (with a fake provider), Docker images and the dashboard.
- Live Claude inference, live Telegram delivery, Supabase Cloud, n8n and the VPS are **blocked** until credentials
  are supplied (see `04-credentials-checklist.md`).
