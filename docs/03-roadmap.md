# D. Implementation Roadmap

Each milestone ends with: tests run → failures fixed → docs updated → report (done / blocked / next).

| Phase | Milestone | Exit criteria (all verified by a command) |
|---|---|---|
| 1 Foundation | M1.1 Monorepo, ADRs, env template | Repo exists; docs A-E written |
| | M1.2 Supabase schema + RLS + seed of 10 agents | Migrations apply on clean PG16; RLS tests pass |
| | M1.3 FastAPI foundation: settings, structured logging, request IDs, health checks (DB, Redis) | `pytest` green; `/health` returns real component status |
| | M1.4 Agent definitions: 10 YAML configs + 10 prompts + validator | Validator passes; seed matches YAML |
| | M1.5 Docker Compose (api, worker, redis, nginx), non-root images | `docker compose up` healthy locally |
| | M1.6 Next.js dashboard foundation (shell, auth gate, theme) | `next build` succeeds |
| 2 Runtime | Model router + usage accounting; Hermes adapter; DirectClaude fallback; per-agent sessions | Router tests; adapter contract test; live test once key exists |
| 3 Telegram | Gateway, secret verification, allowlist, dedupe, rate limit, splitting, commands, onboarding script | Webhook security tests; onboarding script `--check` once tokens exist |
| 4 Orchestration | Task engine, Redis Streams worker, delegation, dependencies, retries, cancellation, memory, approvals | E2E scenario with a scripted fake model |
| 5 Dashboard | All 11 sections backed by API; realtime | Playwright smoke tests against seeded DB |
| 6 Security | RLS audit, permission tests, prompt-injection tests, cost controls, backup/restore test | Security test suite green; restore verified |
| 7 Production | Deploy scripts, monitoring, runbook | Deployment only after CEO authorization |

## Progress log

### 2026-12-05 — Phase 1 complete
| Milestone | Result | Evidence |
|---|---|---|
| M1.1 Monorepo + docs A–E | Done | `docs/00`–`04` |
| M1.2 Schema, RLS, seed | Done | 3 migrations apply to clean PG16; 10 agents, 10 channels, 49 permissions, 11 schedules (disabled); RLS on 19/19 tables; 9 RLS/integrity tests pass |
| M1.3 FastAPI foundation | Done | settings, JSON logs with request IDs and redaction, `/health/live`, `/health` (real DB/Redis/provider/Hermes status) |
| M1.4 Agent definitions | Done | 10 YAML + 10 prompts + shared preamble; validator enforces least privilege and approval-required tools; seed generated from YAML and drift-tested |
| M1.5 Docker | Done | non-root image (uid 10001), read-only rootfs, internal data network, Redis password + no host exposure; local stack healthy through Nginx |
| M1.6 Dashboard foundation | Done | Next 16.5 build passes; brand theme light/dark; auth gate verified in a browser (redirects to `/login`). Signed-in shell **not visually verified** (needs Supabase) |

Total: 30 backend tests passing, ruff clean, dashboard typecheck + lint clean.

Issues found and fixed during verification: tool-name pattern rejected `n8n.trigger`; Redis protected mode refused
container clients (fixed by requiring a password, not by disabling protection); Redis entrypoint `chown` failed under
`cap_drop: ALL` (fixed by running as the `redis` user); image build needed network for the project build backend
(fixed by running from source).

Blocked (credentials): live Claude inference, Telegram bots, Supabase Cloud project + dashboard sign-in, n8n, VPS.

Next: **Phase 2** — model router with usage accounting and budgets, Hermes adapter + contract test,
DirectClaude fallback, isolated per-agent sessions.
