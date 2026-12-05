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

### 2026-12-05 — Phase 2 complete (live inference blocked on API key)
| Milestone | Result | Evidence |
|---|---|---|
| M2.1 Model router | Done | Tier→model mapping in settings (no hardcoded IDs in agents), effort per tier, server-side fallbacks, retries with backoff, circuit breaker with tier step-down, one `model_usage` row per attempt. 18 router tests |
| M2.2 Budgets + usage accounting | Done | Worst-case reservation checked against task, agent daily/monthly and org daily/monthly budgets (Asia/Jakarta periods). Denials audited. Cost from our price book |
| M2.3 Hermes adapter | Done | Contract test against 0.19.0. Locked-down per-agent config. Refuses to run without an explicit key. Dangerous commands fail closed. Real Hermes turn against a fake server in tests and in the hardened container. Only expected requests are sent and egress elsewhere is blocked |
| M2.4 DirectClaude runtime + fallback | Done | Hermes→Direct fallback on runtime errors (not on budget/model errors), audited |
| M2.5 Registry + 10 personalities | Done | `AgentRegistry` merges DB rows with YAML definitions. Paused agents and daily run limits are enforced and audited |
| M2.6 Isolated sessions | Done | Sessions keyed by (agent, channel, chat). History filtered by agent and session, bounded, role alternation repaired. Cross-agent isolation tested |

Total: 82 backend tests passing (including 10 runtime integration tests against Postgres), ruff clean.

Security issues found and fixed: Hermes credential auto-discovery; all tools exposed when `enabled_toolsets=None`;
auto-approved dangerous commands; auxiliary calls to other providers; request dumps on disk; user-message previews in
a shared Hermes log, plus Anthropic SDK DEBUG logs with full request bodies (content loggers now pinned to WARNING).

Blocked: a live call to Claude. With `ANTHROPIC_API_KEY` set, run
`uv run python -m app.cli.live_check --yes --hermes`. It makes one short call per tier and costs a few cents.

Known limitations: the concurrent budget-check overshoot (fix in Phase 4). A Hermes thread cannot be killed on timeout.
Every agent runs on the Direct runtime until a web-search key or the sandbox enables a toolset.

Next: **Phase 3** — Telegram gateway: 10 webhook routes, secret verification, CEO allowlist, dedupe, rate limits,
message splitting, commands, and a bot onboarding script.

### 2026-12-05 — Phase 3 complete (live bots blocked on tokens)
| Milestone | Result | Evidence |
|---|---|---|
| M3.1 Webhook security | Done | Per-bot secret checked in constant time (cross-bot secrets rejected), body size limit, 404 for unknown and unconfigured bots, tokens validated and duplicate tokens detected |
| M3.2 Dedupe | Done | Unique `(agent_id, update_id)` claim. A redelivery is answered 200 and not processed again. `processed_at` tracks completion |
| M3.3 Access control | Done | CEO and extra allowlist, private chats only, strangers ignored silently and audited, CEO-only `/pause` and `/resume`, audited |
| M3.4 Rate limiting | Done | Redis token bucket per user per bot (atomic Lua) |
| M3.5 Replies | Done | UTF-16-aware splitting at natural boundaries, chunk cap, plain text, link previews off, typing indicator |
| M3.6 Commands + agent turns | Done | `/start /help /status /reset /whoami /pause /resume`. Turns go through `AgentRunner` with per-bot sessions. Clear messages for paused agents, run limits, budgets, model errors and a missing provider |
| M3.7 Onboarding script | Done | `app.cli.telegram_setup`: read-only `--check` (getMe and getWebhookInfo, identity and webhook checks), `--register --yes`, `--delete-webhook --yes`, `--record` into `agent_channels` |

Total: 121 backend tests passing, ruff clean. Local Docker stack verified through Nginx with a fake bot: bot without
config 404, wrong secret 401, correct secret 200, redelivery deduplicated, stranger ignored and audited, no token
or secret in the logs.

Bug found and fixed: the log redaction pattern missed tokens inside Bot API URLs (`bot123:...`, no word boundary
between "bot" and the digits). The `httpx` logger, which logs those URLs at INFO, is now pinned to WARNING.

Blocked: live bots. Needed: 10 BotFather tokens, 10 webhook secrets, `TELEGRAM_CEO_USER_ID`, and a public HTTPS
`PUBLIC_API_BASE_URL`, which needs the VPS. Then run `telegram_setup --check`, `--register --yes`, and
`--check --record`.

Known limitation: background processing is in-process until Phase 4.

Next: **Phase 4** — orchestration: durable Redis Streams worker (taking over Telegram processing), task engine,
Arthur's delegation, dependencies, retries, cancellation, memory and approvals.

### 2026-12-05 — Phase 4 complete (live inference blocked on API key)
| Milestone | Result | Evidence |
|---|---|---|
| M4.1 Task engine | Done | Guarded state transitions with a `task_events` trail, claim with a lease, stages plan/execute/wait/consolidate (migration 000004) |
| M4.2 Redis Streams worker | Done | Consumer group, bounded concurrency, ack after the handler returns, `XAUTOCLAIM` takeover, sweep for backoff/lost messages/expired leases. Separate `worker` container in Compose |
| M4.3 Delegation | Done | Arthur plans via structured output. Validated (allowed team, 1–6 subtasks, acyclic, depth ≤ 5, ≤ 20 tasks per tree). Subtasks are created atomically with the parent's move to `wait` |
| M4.4 Dependencies | Done | Dependents start when their inputs complete and are cancelled when an input fails. Results reach the next agent as DATA |
| M4.5 Retries + limits | Done | Exponential backoff for retryable errors. BLOCKED for budget/limits/paused. Execution limit, task and tree cost limits |
| M4.6 Cancellation | Done | Cancels the whole subtree. Running results are discarded through the version check. `/cancel` in Telegram |
| M4.7 Memory | Done | Agent, company and task scopes, checked against grants (company memory is Arthur-only). Full-text retrieval (no pgvector, since no embedding model is chosen). Private memory isolated unless shared |
| M4.8 Approvals | Done | Hash-bound, single use, expiring. Only for granted approval tools. CEO notified, decides in Telegram. **No executors yet** (stated in the bot reply) |
| M4.9 Telegram integration | Done | Messages to Arthur become tasks (deduped per update). Ack and final report go to the chat. `/tasks /task /cancel /approvals /approve /reject` (CEO only) |

Total: 157 backend tests passing (17 engine E2E with a scripted model, 4 Telegram→queue→worker→engine E2E), ruff
clean. Compose stack verified with the worker as its own container: a webhook update was queued and processed by
the worker container, no token or secret appeared in the logs.

Blocked: live runs (`ANTHROPIC_API_KEY`), live bots (tokens + VPS).

Known limitations: approved actions are not executed (no integrations). The atomic budget reservation is not
done yet (bounded by the tree cost limit). A worker can repeat a turn that runs longer than the reclaim timeout.

Next: **Phase 5** — dashboard sections backed by the API (tasks, agents, approvals, memory, usage) with realtime
updates.

### 2026-12-05 — Phase 5 complete (cloud Supabase blocked)
| Milestone | Result | Evidence |
|---|---|---|
| M5.1 Dashboard API | Done | `/api/v1`: me, overview, agents (+detail with composed prompt, permissions, runs, schedules), conversations, tasks (+detail with subtasks, events, approvals), approvals, workflows, knowledge, analytics, costs, settings, audit |
| M5.2 Auth + roles | Done | Supabase JWT verified (JWKS or HS256, audience, expiry, no `alg: none`). Membership required. Viewer reads; owner/admin writes with MFA (`aal2`). Organization-scoped queries |
| M5.3 Writes | Done | Create task (503 while no model provider), cancel subtree, retry failed, approve/reject (once, bound to the hash; "not executed" stated), pause/resume agent, budgets and run limit. All audited |
| M5.4 Realtime | Done | SSE change stream from the backend, relayed by the dashboard; pages refresh on change. Live indicator in the header |
| M5.5 Eleven sections | Done | Overview, Employees, Conversations, Tasks (kanban), Approvals, Workflows, Knowledge Base, Analytics, Cost Center, System Health, Settings. All read from the API; empty states instead of sample data |
| M5.6 E2E | Done | Playwright against a production Next build + real backend + local Postgres/Redis, with a fake Supabase Auth server issuing HS256 tokens (`npm run e2e`) |

Total: 164 backend tests passing (7 new dashboard API tests: auth failures, roles/MFA, org isolation, audited
writes, SSE). 8 Playwright smoke tests passing: sign-in and rejection, all 11 sections with real data, an
employee prompt and an audited pause, viewer read-only, owner without MFA blocked, approval decided once,
retry of a failed task, and the board updating live when another session cancels a task. Typecheck, lint and
`next build` clean. Backend image rebuilt, and the v1 routes were checked inside it.

Charts use two categorical slots validated for lightness, chroma, colour-vision deficiency and contrast in both
themes. Every chart has hover tooltips, a legend (for two or more series) and a table view.

Blocked: sign-in against the real Supabase project (URL, publishable key, JWKS). Live data needs the API key and bots.

Known limitations:
- Schedules are listed but not editable or executed (scheduler is Phase 6).
- Members are managed in Supabase, not invited from the dashboard.
- No prompt editing from the UI yet.
- VPS resource metrics are not collected.
- The SSE stream polls the database (2 s per connection), which is fine for a handful of operators.
- The dashboard is not containerized yet (Phase 6, with deployment).

Next: **Phase 6** — security hardening and cost controls: atomic budget reservation, scheduler, sandbox for
workspace tools, dashboard container, rate limits, backups.

### 2026-12-05 — Phase 6 complete (security + cost controls; cloud credentials still blocked)
Exit criteria "security test suite green; restore verified": **met** locally (Postgres 16 with the Supabase shim,
Redis, Docker). Not yet repeated against the real Supabase project (blocked).

| Milestone | Result | Evidence |
|---|---|---|
| M6.1 RLS / grant audit | Done | `test_security_db_audit.py`: every table has RLS; grants limited to an explicit SELECT allowlist; every policy tenant-scoped and SELECT-only; SECURITY DEFINER functions pin `search_path`; views are `security_invoker`; generic cross-tenant leak check over every table |
| M6.2 Permission matrix | Done | `test_security_permissions.py` enumerates **every** route: only health + Telegram webhooks are public; no/bad token 401, non-member 403, viewer/aal1 writes 403, viewer reads 200 (audit 403) |
| M6.3 Prompt injection | Done | Untrusted text is HTML-escaped inside DATA blocks (cannot open/close/forge blocks); a "fooled" model cannot create approvals, write company memory or message the CEO — each attempt is denied and audited; oversized plans fail |
| M6.4 Atomic budgets | Done | ADR-013. Reservation under an advisory lock for task/agent/org scopes; 20 concurrent $1 calls against $5 → exactly 5; released after usage is recorded; timed-out Hermes runs keep theirs until expiry |
| M6.5 Scheduler | Done | ADR-010. Cron parser, optimistic claim + dedupe key (fires once with concurrent workers), missed runs fire once, invalid cron disables the job, job cap bounds the task tree. Dashboard: enable/disable + edit cron (MFA, audited) |
| M6.6 Rate limits | Done | Per-user Redis token buckets (reads 600/min, writes 30/min) → 429 + `Retry-After`; nginx `limit_req` per IP |
| M6.7 Backup / restore | Done | `infra/scripts/backup.sh`, `restore.sh` (ADR-014). Round-trip test compares data, RLS, policies, grants and function ACLs; refuses non-empty targets, missing `--yes`, tampered backups |
| M6.8 Dashboard container | Done | Next standalone image (non-root, read-only rootfs, healthcheck); compose `dashboard` service on the edge network only, no secrets; nginx routes `agents.prcuisa.com`, SSE unbuffered. Full local stack verified through nginx |
| M6.9 Security headers | Done | CSP, frame-ancestors none, Permissions-Policy, COOP, no `X-Powered-By` (Next); nosniff/Referrer/XFO/HSTS once (nginx). E2E fails on any CSP violation |
| M6.10 Workspace sandbox | **Deferred** | ADR-012: file/terminal/code tools stay disabled and stripped; tested |

Security findings fixed during this phase:
1. `anon` could execute the RLS helper functions `is_org_member` / `has_org_role` → revoked (migration 000005).
2. `anon`/`authenticated` had USAGE on `audit_logs_id_seq` → revoked.
3. Restoring a dump into a Supabase-style database re-granted `ALL` on every table to `anon`/`authenticated` via
   default privileges → `restore.sh` revokes and re-applies the dump's ACLs.
4. (Phase 5 bug) the dashboard used task statuses that do not exist (`RUNNING`/`WAITING`), so running tasks never
   appeared on the board or as cancellable → fixed to the database enum, with an E2E fixture.

Total: 213 backend tests passing (47 in the Phase 6 security/cost/scheduler/backup suites), ruff clean.
11 Playwright tests passing against the standalone server the container runs. Typecheck, lint, `next build`
clean. Backend and dashboard images built; the stack ran under Compose (api, worker, dashboard, redis, db, nginx).

Blocked: everything that needs real credentials — Anthropic key, Telegram tokens + CEO ID, Supabase project (to
repeat the audit and a restore there), n8n, VPS.

Known limitations:
- Workspace tools have no sandbox (deferred, ADR-012).
- CSP keeps `'unsafe-inline'` for scripts (App Router inline payload); no nonces.
- A budget reservation expires after 20 min; a longer run stops being counted while it runs.
- The worker container exits (and restarts) until a model key or a bot is configured — by design, logged clearly.
- Backups must be scheduled on the host (cron/systemd timer) once the VPS exists.

Next: **Phase 7** — deployment to the VPS behind Cloudflare (needs the CEO's explicit authorization), live
credentials, webhook registration, monitoring and alerting, scheduled backups, n8n integration.

### 2026-12-05 — Phase 7 built and verified locally (production deploy not performed)
Nothing has been deployed. That needs the CEO's explicit authorization **and** credentials that do not exist yet
(VPS, Cloudflare, Supabase project, Anthropic key, bot tokens). Everything below was verified locally.

| Milestone | Result | Evidence |
|---|---|---|
| M7.1 Critical scenario E2E | Done (scripted model) | `test_critical_scenario.py`: the CEO's Telegram message → Arthur's plan → Athena → Nova (uses the research) → Ledger + Pixel (use the PRD) → consolidation → proposal to the CEO. The dashboard task view shows the tree and dependencies; the audit log has every step per agent; model usage is recorded per task |
| M7.2 Monitoring + alerts | Done | ADR-016. Every item in the brief's list, configurable `ALERT_*`, `alerts` table (RLS), CEO notified on open/escalate/renotify/resolve, notification retry, unclean worker restart detection; System Health lists alerts (E2E) |
| M7.3 Scheduled reports | Done | Results of scheduled runs (daily briefing, the 20:00 CEO summary, ...) go to the CEO from the agent's own bot, or from Arthur's; no intermediate "on it" message |
| M7.4 Health checks | Done | New `worker` (heartbeat) and `n8n` (`/healthz`) components; public `/health/summary` (states only); the full `/health` is internal |
| M7.5 n8n | Done (client), workflows: none | Signed outbound webhooks + health check; optional Compose profile with n8n 3.4.4 pinned by digest. Verified locally: n8n starts read-only with all capabilities dropped, and our health check passes against it |
| M7.6 Production config | Done | `app.cli.preflight` (about 25 checks, never prints values; fails on a service key in a browser variable, workspace tools on, MFA off, http CORS, placeholders, local DB, missing migrations, ...) |
| M7.7 Deployment scripts | Done | `migrate.sh` (transactional, recorded, idempotent, refuses edited files), `deploy.sh` (production guards, preflight in the new image, health gate, **automatic rollback**: exercised with a deliberately broken release), `members` CLI, systemd backup timer, Cloudflare IP updater |
| M7.8 Nginx production | Done | Real IPs from Cloudflare; Telegram IP allowlist on webhooks; `api.` exposes only webhooks + liveness/summary; `status.` host; `n8n.` with WebSockets. Tested by running the production config against the stack |
| M7.9 Documentation | Done | 05 installation, 06 production deployment, 07 operations runbook, 08 VPS hardening, ADR-016/017, README index |

Findings fixed during this phase:
1. HSTS was never sent: nginx drops server-level `add_header` in a location that sets its own headers. This had
   been the case since Phase 1. The header now lives in the shared snippet, verified on every host.
2. The public `api.` host exposed `/api/v1`, `/docs` and the detailed `/health` (internal hostnames and
   configuration hints). Only the webhook and status paths are public now.
3. Supabase connectivity: the direct database host is IPv6-only and the transaction pooler breaks asyncpg's
   prepared statements. The guide now says to use the session pooler, and port 6543 turns the statement cache off.
4. The local stack did not mount migration 000006; a drift test now checks every migration and nginx snippet.
5. The permission test allowlisted a non-existent `/health/ready` route; replaced with the real public routes.

Totals: 257 backend tests passing, ruff clean; 11 Playwright tests passing (now including alerts); typecheck,
lint and build clean. Backend and dashboard images rebuilt; `deploy.sh local` deployed and verified them.

**Definition of done (brief section 20): status**

| Criterion | Status |
|---|---|
| All ten agents registered; configurations valid | ✅ verified (tests, seed) |
| All ten Telegram integrations can be connected and tested | ⏳ code + `telegram_setup --check/--register` ready; **needs the ten tokens** |
| CEO access control | ✅ Telegram allowlist + dashboard roles/MFA (tests) |
| Claude inference with valid API credentials | ⏳ router, pricing, `live_check` ready; **needs the API key** |
| Hermes adapter works with the installed version | ✅ contract tests against hermes-agent 0.19.0; a live turn needs the key |
| Task orchestration, delegation, memory, approvals | ✅ (engine tests + critical scenario) |
| Dashboard shows actual backend data | ✅ (E2E against the real API) |
| Agent costs tracked; audit logs persisted | ✅ |
| Critical security tests pass | ✅ |
| Docker deployment works | ✅ locally (deploy, health gate, rollback); ⏳ on the VPS |
| Backup and restore verified | ✅ round trip locally; ⏳ against Supabase |
| Documentation matches the implementation | ✅ reviewed in this phase |

Next: the CEO supplies the credentials and authorizes the production deploy. Then follow
docs/06-production-deployment.md sections 1–9 and run the live verification (section 6).

### 2026-12-05 — Multi-provider models (ADR-018)
Every tier can now run on any provider, paid or free: native Claude, plus one OpenAI-compatible provider with
presets for OpenAI, Gemini, Groq, OpenRouter, DeepSeek, Mistral, xAI, Together, Cerebras, Ollama and LM Studio, and
custom endpoints. Model specs are `provider:model`. Cross-provider fallbacks come from `MODEL_FALLBACKS`. Free and
local models cost $0, and other paid models need a price. Health, preflight and `live_check` are provider-aware.
Hermes stays Anthropic-only.
Verified: provider against a mock transport and once over real HTTP to a local stub server, routing and fallbacks
across providers, preflight configurations with no Claude key. **Not verified: a live call to any vendor (no
keys).**
