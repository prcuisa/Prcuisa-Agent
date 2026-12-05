# B. Architecture Decision Record

Status values: **Accepted** (in force), **Proposed** (to be confirmed by the CEO).

---

## ADR-001 — Monorepo layout
**Accepted.**
```
prcuisa-workforce/
  backend/      FastAPI API, orchestrator, workers, Hermes adapter, model router (Python 3.13, uv)
  dashboard/    Agent Studio (Next.js App Router, TypeScript, Tailwind, shadcn/ui)
  agents/       Ten agent definitions (YAML) and ten system prompts (Markdown) - source of truth for the registry
  supabase/     SQL migrations + seed
  infra/        Docker Compose, Nginx, backup/restore, deployment scripts
  docs/         Decisions, guides, runbook
```
One repository keeps the agent definitions, the schema that stores them and the code that runs them in lock-step.

## ADR-002 — Hermes is embedded in-process behind an adapter, one installation for all ten agents
**Accepted.**

Inspected `hermes-agent==0.19.0` (Nous Research, MIT). Its documented Python entry point is
`run_agent.AIAgent(...)` with `run_conversation(user_message, system_message, conversation_history, task_id)`,
returning a dict containing `final_response`, `messages`, `completed`, `failed`, `error`. Relevant constructor
arguments that exist in this version: `provider`, `api_mode`, `api_key`, `base_url`, `model`, `max_iterations`,
`enabled_toolsets`, `disabled_toolsets`, `skip_memory`, `skip_context_files`, `session_id`, `platform`, `user_id`,
`quiet_mode`, `max_tokens`. After a run, the instance exposes `session_input_tokens`, `session_output_tokens`,
`session_cache_read_tokens`, `session_cache_write_tokens`, `session_estimated_cost_usd`.
`hermes_constants.set_hermes_home_override()` sets a per-context `HERMES_HOME` (a `ContextVar`).

Decision:
- **One Hermes install** in the backend image. Each run constructs a fresh `AIAgent` with that agent's identity,
  model, toolsets and a per-agent `HERMES_HOME` (`/data/hermes/<agent_slug>`), giving ten isolated workspaces
  without ten runtimes.
- Hermes' own Telegram gateway, memory store and cron are **not** used. PRCUISA owns those concerns (Telegram
  multi-bot gateway, Postgres memory, scheduler) so that they are auditable, organization-scoped and permissioned.
  Hermes is run with `skip_memory=True` and `skip_context_files=True`; PRCUISA injects curated memory into the
  system prompt.
- Hermes toolsets are mapped from PRCUISA tool-permission profiles. An agent only gets toolsets its profile allows
  (e.g. Pixel never gets `terminal` with write access; Ledger gets none that touch the outside world).
- All Hermes calls go through `HermesRuntimeAdapter` implementing the `AgentRuntime` protocol. A second
  implementation, `DirectClaudeRuntime`, calls the model router without tools. If Hermes breaks or changes,
  agents degrade to `DirectClaudeRuntime` instead of failing.
- **Security finding:** when `api_key` is empty, Hermes falls back to `resolve_anthropic_token()`, which can pick up
  local Claude Code / subscription OAuth credentials. The adapter refuses to build an agent without an explicit
  production API key. This enforces the rule "no Claude Pro session reuse as an application API".

Hardening findings from Phase 2. Each was verified against the installed 0.19.0 and has a test in
`backend/tests/test_hermes_runtime.py`:
- `enabled_toolsets=None` exposes **all 28 tools**, while `[]` exposes none. The adapter always passes a list.
- In a non-interactive context, Hermes **auto-approves dangerous terminal commands**. It only denies them when
  `HERMES_CRON_SESSION=1` and `approvals.cron_mode: deny` are both set. The adapter sets both, so it fails closed.
- Auxiliary LLM calls (compression, titles, vision, and others) auto-detect a provider chain that includes
  OpenRouter/Nous. The per-agent `config.yaml` turns those features off and pins every auxiliary task to Anthropic.
- With a loopback or private `base_url`, Hermes probes local-server endpoints. After a turn it also sends
  `GET /models` and `GET /v1/models` to the configured host. Setting an explicit `model.context_length` stops the
  probes. The post-turn GETs only ever go to the configured model host, and the tests check this.
- On an API error Hermes writes `sessions/request_dump_*.json`, which holds the prompts and the conversation but not
  the key. The adapter deletes these files after every run.
- Logging, `state.db` and `logs/agent.log` use the **process** `HERMES_HOME` root, not the per-agent override.
  `agent.log` recorded user-message previews at INFO. Fix: the content-bearing loggers (Hermes, plus the Anthropic
  SDK, which logs full request bodies at DEBUG) are pinned to WARNING whatever `LOG_LEVEL` is. The locked-down
  config is also written to the root. Verified in the hardened container (read-only rootfs, `cap_drop: ALL`): there
  were no message previews and no key in any Hermes log.
- Runtime selection: in `auto` mode an agent runs on Hermes only if it has at least one usable toolset. Otherwise it
  runs on `DirectClaudeRuntime`. Today `web` needs a web-search API key, and workspace toolsets (`file`, `terminal`,
  `code_execution`) stay off (sandbox deferred, ADR-012), so **every agent currently runs on the Direct
  runtime**. Hermes is installed, tested and used as soon as a toolset is enabled. If Hermes fails, the run falls
  back to Direct, and the fallback is audited (`runtime.fallback`).
- A timed-out Hermes thread cannot be killed. It finishes in the background, bounded by `max_iterations`, and the
  run is recorded as failed.

## ADR-003 — Central model router; provider-agnostic interface
**Accepted.** `ModelRouter.complete(request) -> ModelResult` is the only path to a model. Agents ask for a *tier*
(`lightweight`, `default`, `strong`), never a model ID. Tier → model ID comes from configuration
(`LIGHTWEIGHT_MODEL_ID`, `DEFAULT_MODEL_ID`, `STRONG_MODEL_ID`) and can be overridden per agent in the database.
Routing inputs: requested tier, agent role, estimated context size, remaining task/agent/day budget, provider
availability (circuit breaker), retry policy. Every call writes a `model_usage` row (model, tokens, estimated cost,
duration, error). Prices are configuration, not code. Any provider can serve a tier (ADR-018).

Recommended initial configuration (current Anthropic models, verified against the Claude API reference on
2026-12-05):

| Tier | Model ID | $ / MTok in / out |
|---|---|---|
| strong | `claude-opus-5-5` | 4 / 20 |
| default | `claude-sonnet-5-5` | 2 / 10 |
| lightweight | `claude-haiku-5-5` | 0.10 / 0.50 (≤100K prompt) |

This is a CEO cost decision; the values live only in `.env` and `system_settings`.

## ADR-004 — Anthropic SDK pinned to `anthropic==0.87.0`
**Accepted, revisit quarterly.** Hermes 0.19.0 pins `anthropic==0.87.0` in its `anthropic` extra. The newest SDK
(2.17.0) would put two incompatible SDK majors in one process. The router uses only stable surfaces available in
0.87.0 (`AsyncAnthropic.messages.create`, `usage.input_tokens`, `output_tokens`, `cache_creation_input_tokens`,
`cache_read_input_tokens`, typed exceptions). Upgrading is gated on a Hermes release that supports the newer SDK.

## ADR-005 — Telegram: one FastAPI gateway, ten webhook routes, no polling
**Accepted. Implemented in Phase 3.** `POST /telegram/webhook/{agent_slug}`. Each bot is registered with its own
`secret_token`, and that token is checked in constant time against `X-Telegram-Bot-Api-Secret-Token`. One bot's
secret is never accepted on another bot's route. We call the Bot API with `httpx` directly instead of using
`python-telegram-bot`, which keeps dependencies small and the behaviour explicit and testable.

Fast path, done before replying to Telegram:
1. An unknown or unconfigured bot gets 404, the same as any missing route.
2. A wrong secret gets 401.
3. A body over 1 MB gets 413.
4. The update is parsed. A malformed update from an authenticated sender gets 200 with `ignored`, so Telegram does
   not keep redelivering it.
5. The update is claimed by inserting a row with the unique key `(agent_id, update_id)`. A redelivery gets
   200 with `duplicate`.
6. The handler returns 200 and processing continues in the background.

Processing:
- Only private chats with a human sender are handled. Groups, bots, edited messages and non-text updates are
  ignored.
- Allowlist: `TELEGRAM_CEO_USER_ID` plus `TELEGRAM_ALLOWED_USER_IDS`. Other users are ignored **silently** and the
  attempt is audited (`telegram.message`, `denied`).
- Rate limit: a per-user, per-bot token bucket in Redis, using an atomic Lua script. If Redis is unavailable the
  limiter lets messages through. Only allowlisted users reach it, and `BudgetGuard` still caps spend.
- Commands: `/start`, `/help`, `/status`, `/reset`, `/whoami`, `/pause`, `/resume`. Pause and resume are CEO-only
  and audited. `/reset` archives the session key, so the history is kept but the next message starts a new
  conversation.
- Everything else is an agent turn through `AgentRunner`, in that bot's own session keyed by agent and chat.
  Paused agents, run limits, exhausted budgets and model failures each produce a clear reply with a reference ID.
- Replies are plain text (no `parse_mode`) with link previews disabled. They are split at paragraph, line,
  sentence or word boundaries to fit Telegram's 4096 UTF-16 code-unit limit, capped at 8 messages.
- `processed_at` is set once handling finishes. A failure leaves it NULL, so stuck updates stay visible.
- Turns for the same bot and chat run one at a time behind a lock.

**Phase 3 limitation:** background processing is an in-process asyncio task. If the API restarts mid-turn, that
update is lost; it stays in `telegram_updates` with `processed_at IS NULL`. The Phase 4 Redis Streams worker
replaces this with a durable queue and retries.

Bot tokens appear in Bot API URLs. Three things keep them out of logs: the `httpx` logger is pinned to WARNING,
log values are scanned for token-shaped strings, and client errors never include the URL. A check in the
container confirmed that neither the token nor the secret appeared in the logs.

## ADR-006 — Task engine on Postgres (source of truth) + Redis (queue)
**Accepted. Implemented in Phase 4** (`backend/app/orchestration/`).

Postgres holds all task state in `tasks` and `task_events`. Redis Streams with a consumer group carry only IDs:
the `prcuisa:tasks` stream for task work and the `prcuisa:telegram` stream for accepted Telegram updates. Every
state change is a guarded `UPDATE`: it checks the expected status (and the claimed `version` for running tasks)
and writes a `task_events` row in the same transaction. A duplicated or redelivered message is therefore harmless.

- **Claim:** a task moves `QUEUED → IN_PROGRESS` only when all of these hold:
  - its stage is not `wait`;
  - its backoff (`not_before`) has passed;
  - `execution_count < max_executions`;
  - every dependency is `COMPLETED`.

  The claim sets a lease of `max_runtime_seconds + 60`.
- **Stages** (`tasks.stage`, migration 000004):
  - `plan`: Arthur either answers or delegates. The structured output is checked: allowed agents only, 1–6
    subtasks, unique keys, an acyclic dependency graph, depth ≤ 5, and at most 20 tasks per tree.
  - `execute`: a specialist does the work.
  - `wait`: the parent waits for its subtasks.
  - `consolidate`: Arthur merges the results. The parent is resumed exactly once, by a guarded `UPDATE`, when
    every child has settled (`COMPLETED`, `FAILED`, `CANCELLED` or `BLOCKED`).
- **Dependencies:** when a subtask completes, the queued siblings whose dependencies are now all met are
  enqueued. When a subtask fails, is blocked or is cancelled, the siblings that depend on it (directly or
  transitively) are cancelled with a reason, and Arthur reports them.
- **Failure policy:**
  - Retried with exponential backoff (`TASK_RETRY_BASE_S × 2^n`), up to `max_retries` and never beyond
    `max_executions`: model/provider errors, timeouts, invalid structured output, and expired leases (a worker
    died).
  - `BLOCKED` for a human: exhausted budgets, run limits, paused agents, and the task-tree cost limit
    (`TASK_TREE_COST_LIMIT_USD` per CEO request; each subtask also gets its own limit).
  - `FAILED`: refusals and permission problems.
- **Cancellation:** `cancel_tree` cancels a task and every unfinished descendant with a recursive CTE, which bumps
  their versions. A worker still running one of them then fails its guarded update and discards the result.
- **Worker:** consumes both streams with bounded concurrency. It acknowledges a message once the handler returns,
  and uses `XAUTOCLAIM` to take over messages a dead consumer never acknowledged.
- **Sweep** (every few seconds): re-enqueues tasks whose backoff has passed or whose queue message was lost (`QUEUED`
  for more than 2 minutes), retries tasks with expired leases, and expires approvals.
- **Recovery:** if Redis loses data, the sweep rebuilds the queue from Postgres.
- **Where it runs:** in Compose the worker is its own container and the API sets `WORKER_EMBEDDED=false`. A
  single-process deploy can keep the worker inside the API.

**Structured outputs:** plans and work results use `output_config.format` (JSON schema). This forces the direct
runtime for those calls, because Hermes cannot enforce a schema. Limits that JSON schema cannot express are checked
in Pydantic, and a violation is a retryable failure.

**Prompt-injection posture:** results from other subtasks and stored memories reach the model inside `<result>`
and `<memory>` blocks marked as DATA. Closing tags inside that content are neutralised so it cannot break out of
its block.

## ADR-007 — Supabase Postgres, RLS everywhere, backend uses a privileged connection
**Accepted.**
- All tables have RLS enabled. Dashboard users (Supabase Auth, `authenticated` role) can only read rows of
  organizations they belong to (`organization_members`). Writes from the dashboard go through the FastAPI API,
  which re-checks role and permission; direct table writes from the browser are limited to nothing by default.
- Secrets (bot tokens, webhook secrets) are **never stored in tables** readable by `authenticated`; they stay in
  backend environment variables. `agent_channels` stores only the bot username, the token's environment
  variable *name*, and connection status.
- Local tests run migrations against plain Postgres 16 with a small shim that creates `auth.users`, `auth.uid()`,
  and the `anon`/`authenticated`/`service_role` roles, so RLS policies are verified with real `SET ROLE` queries.
  The shim lives in `supabase/test/` and is never applied to Supabase Cloud.
- pgvector is **not** enabled yet: no embedding model/dimension has been chosen (brief rule). Memory retrieval uses
  Postgres full-text search plus recency/importance scoring until then.

## ADR-008 — Approvals bound to a payload hash, single use, expiring
**Accepted. Implemented in Phase 4** (`app/orchestration/approvals.py`).

`action_hash = sha256(canonical_json({org, agent, task, action, payload}))`. Executing an action requires an
approval that is `APPROVED`, unexpired, unconsumed, and whose stored hash equals the hash of the action about to
run. Consumption is an atomic `UPDATE ... WHERE consumed_at IS NULL RETURNING`. Any change to the payload produces
a different hash, so it needs a new approval.

- **Who may request:** an agent may only request approval for a tool its YAML grants with
  `requires_approval: true` (for example Echo → `content.publish`). The other route is `decision.request`, for
  agents holding `approvals.request` (Arthur). Any other request is denied and audited.
- **Notification and decision:** the CEO is told through Arthur's bot and decides with `/approve <id>` or
  `/reject <id> <reason>`. A decision is accepted once and only before expiry (72 h by default). The decider's
  Telegram ID is recorded, and pending approvals expire in the sweep.
- **Execution:** **no action executors exist yet**, because the publishing, deployment and other integrations are
  not built. An approved action is therefore recorded with
  `execution_result = {"executed": false, "reason": "no executor ..."}`, and the bot tells the CEO that nothing
  was performed. Executors arrive with each integration and must call `consume()`.

## ADR-009 — Dashboard auth: Supabase Auth + MFA (TOTP), roles in our tables
**Accepted.** Roles: `owner` (CEO), `admin`, `viewer`. Administrative actions (approve, pause agent, edit prompts,
edit schedules) require `owner`/`admin` **and** an `aal2` (MFA-verified) session, checked by the API from the
Supabase JWT.

**Implemented in Phase 5:**
- **Token verification (backend, `app/api/auth.py`):** the dashboard forwards the user's Supabase access token as
  `Authorization: Bearer`. The API verifies it with JWKS (`SUPABASE_JWKS_URL`, ES256/RS256) or the legacy HS256
  secret, requiring `exp`, `sub` and audience `SUPABASE_JWT_AUDIENCE` (`authenticated`). `alg: none` and other
  algorithms are rejected. Membership is then read from `organization_members` for the configured organization:
  a valid user who is not a member gets 403.
- **Reads:** any member. **Writes** (`require_writer`): owner/admin, plus `aal2` while `REQUIRE_MFA_FOR_WRITES=true`.
  Every write is audited (`actor_type=user`, `via=dashboard`). The audit log is readable by owner/admin only.
- **Organization isolation:** every query is scoped by the caller's organization id. Another organization's task
  answers 404, for reads and writes alike.
- **Dashboard (Next.js):** pages are server components that call the API from the server with the session token, so
  the browser never sees the backend's address. Writes go through server actions, which the backend re-authorizes.
  The UI also disables controls the caller cannot use, as a convenience only.
- **Realtime:** `GET /api/v1/events` is a server-sent event stream. It polls `task_events`, approvals and agent
  updates every 2 s and ends when the token expires. The dashboard relays it through its own `/api/events` route,
  and the client refreshes the page's server data on each change. Supabase Realtime was not used: it cannot be
  verified without a cloud project, and the backend already knows the caller's organization.

## ADR-010 — Scheduling inside the backend (APScheduler-free, DB-driven)
**Accepted. Implemented in Phase 6** (`app/orchestration/cron.py`, `app/orchestration/scheduler.py`).

- **Where it runs:** inside the worker's maintenance loop (`SCHEDULER_INTERVAL_S`, default 30 s), only when the
  task engine can run. It writes a Redis heartbeat; the Workflows page shows "not running" without one.
- **Cron:** our own 5-field parser (no new dependency). Day-of-month and day-of-week use classic OR semantics.
  Times are evaluated in the job's timezone (`Asia/Jakarta`); non-existent local times (DST gaps) are skipped.
- **Exactly once per slot:** instead of an advisory lock, each due job is claimed with
  `UPDATE ... SET next_run_at = <next> WHERE id = $1 AND next_run_at = <old>`. Only one worker wins; the task is
  submitted with `dedupe_key = sched:<job>:<slot>`, so even a retry after a crash cannot create a second task.
- **Missed runs** (worker down) fire once, not once per missed slot. A newly enabled job waits for its next slot.
- **Budget:** a scheduled task is an ordinary task, so the agent/org budget reservation (ADR-013) applies. The
  job's `max_cost_usd` becomes the task tree's cost limit (it can only lower `TASK_TREE_COST_LIMIT_USD`).
- **Invalid cron** disables the job and records `last_error`. `PATCH /api/v1/schedules/{id}` (owner/admin + MFA,
  audited) enables/disables and edits the cron, validating it first.

## ADR-011 — Production deploy is never automatic
**Accepted.** Deployment scripts exist, but `deploy.sh production` refuses to run without an explicit
confirmation flag, and agents (Atlas, Orbit) can only *request* a deployment through the approval engine.

## ADR-012 — Workspace tools (file/terminal/code execution) stay disabled; sandbox deferred
**Accepted (Phase 6).** Hermes' `file`, `terminal` and `code_execution` toolsets would run inside the API/worker
container, next to the database credentials and the model key. A safe sandbox needs a separate, network-less,
resource-limited runner (for example a gVisor/Firecracker container per run) with its own approval flow, and it
cannot be meaningfully verified before the VPS exists. Until then:
- `HERMES_ALLOW_WORKSPACE_TOOLS=false` (default), and `effective_toolsets()` strips the three toolsets even if an
  agent declares them. Only Atlas declares them. A test asserts that no other agent does and that they are stripped.
- No agent gets a shell. Revisit when an agent has a concrete task that needs one.

## ADR-013 — Atomic budget reservations
**Accepted (Phase 6).** Every model call (router) and every Hermes run first **reserves** its worst-case cost in
`budget_reservations`, inside one transaction holding a per-organization advisory lock
(`pg_advisory_xact_lock(hashtextextended('budget:' || org, 0))`). The check sums recorded usage **plus live
reservations** for the task, the agent (day and month) and the organization (day and month). If any limit
would be exceeded, nothing is reserved and the call is refused. The reservation is released after the actual
usage is recorded.
- Reservations expire (`reservation_ttl_s`, 20 min) so a crashed process cannot hold budget forever.
- A Hermes run that times out keeps its reservation until it expires, because its thread cannot be killed and may
  still spend.
- Test: 20 concurrent reservations against a $5 limit with $1 each succeed exactly 5 times.
- `budget_reservations` is backend-only: RLS on, no grants to `anon`/`authenticated`.

## ADR-014 — Backups and restore
**Accepted (Phase 6).** Supabase's own daily backups are the first line. `infra/scripts/backup.sh` adds an
independent, portable copy: `pg_dump -Fc` of the `public` schema, a data-only dump of `auth.users` (so
memberships keep their user ids), a row-count manifest and SHA-256 checksums (optionally GPG-encrypted), with
retention. `infra/scripts/restore.sh` restores into an **empty** database only, requires `--yes`, verifies the
checksums, and runs in one transaction.

Finding fixed during the restore test: Supabase-style default privileges re-grant `ALL` on every restored table
to `anon`/`authenticated`. The restore therefore revokes all API-role privileges and then re-applies exactly the
ACLs recorded in the dump. The test compares data, RLS flags, policies, grants and function ACLs with the source.

## ADR-015 — Rate limits and security headers
**Accepted (Phase 6).**
- **API:** per-user token buckets in Redis: reads 600/min (burst 120), writes 30/min (burst 10). Exceeding them
  answers 429 with `Retry-After`. Telegram keeps its own per-chat limit. Nginx adds per-IP `limit_req` in front.
- **Dashboard headers** (`next.config.ts`): CSP with `default-src 'self'`, `connect-src` limited to this app and
  the Supabase origin, `frame-ancestors 'none'`, `object-src 'none'`, `base-uri 'self'`, `form-action 'self'`,
  no `unsafe-eval` in production; plus `Permissions-Policy`, COOP, and no `X-Powered-By`. `script-src` keeps
  `'unsafe-inline'` because the App Router streams inline scripts and nonces would make every page dynamic.
  The E2E suite fails on any CSP violation.
- **Nginx** is the single source of `nosniff`, `Referrer-Policy`, `X-Frame-Options` and HSTS; upstream copies are
  hidden so headers are not duplicated. `/api/events` (SSE) is proxied without buffering.

## ADR-016 — Monitoring and alerts inside the worker
**Accepted (Phase 7).** `app/orchestration/monitor.py` evaluates the brief's monitoring list every
`ALERT_CHECK_INTERVAL_S`: model errors, Telegram delivery failures (counted in Redis by the gateway), failed tasks
and schedules, queue stall/backlog, cost thresholds (org day/month, agent day), open model circuits, and unclean
worker restarts (liveness hash per worker host, `event.*` alerts that auto-resolve after an hour).
- One **open** row per condition in `alerts` (partial unique index); occurrences and last-seen are updated.
- The CEO is told through the coordinator's bot when an alert opens, escalates to critical, is still open after
  `ALERT_RENOTIFY_HOURS`, or resolves. A failed notification is retried on the next tick.
- Members read alerts (`GET /api/v1/alerts`, System Health page). RLS: SELECT for members only.
- Limitation by design: a monitor inside the stack cannot report the stack being down. An external uptime monitor
  watches `status.prcuisa.com` (`/health/summary`).

## ADR-017 — Deployment: scripted, verified, reversible; minimal public surface
**Accepted (Phase 7).**
- `infra/scripts/migrate.sh` applies migrations in order, one transaction each, recorded in
  `prcuisa_meta.applied_migrations` (private schema); edited migrations are refused.
- `infra/scripts/deploy.sh production` requires `--confirm-production`, a typed confirmation on a terminal, a
  clean git tree and a `chmod 600` env file. It runs `app.cli.preflight --check-db` inside the new image before
  replacing anything, gates on container health and `/health/summary`, and rolls back to the previous version
  automatically. Rollback was exercised locally with a deliberately broken release.
- Public surface: `api.` serves only Telegram webhooks (Telegram IP ranges, real IP restored from Cloudflare) and
  `/health/live|summary`; `/api/v1`, `/health` details and docs are internal only. `status.` serves states
  without details. HSTS is set in the shared snippet (server-level `add_header` is not inherited by locations).
- Supabase connection: session pooler (IPv4, prepared statements OK); with the transaction pooler (6543) the
  asyncpg statement cache is disabled automatically.
- n8n runs as an optional Compose profile (pinned 3.4.4 by digest), receives no application secrets, and sits
  behind Cloudflare Access in addition to its own login.

## ADR-018 — Any model provider, paid or free, behind the same router
**Accepted.** The router (ADR-003) now resolves *model specs*: `provider:model` (`groq:llama-3.3-70b-versatile`,
`ollama:qwen3:8b`, `openrouter:<model>:free`) or a bare id of `DEFAULT_MODEL_PROVIDER`, so existing Claude-only
configurations are unchanged. Only a known provider name counts as a prefix (split on the first colon), so
model ids that contain colons still work.
- **Two provider implementations.** The native Anthropic provider (unchanged: SDK, effort, server-side
  fallbacks) and one generic **OpenAI-compatible Chat Completions** provider (raw httpx, no SDK, no retries) that
  covers OpenAI, Gemini's OpenAI-compatible endpoint, Groq, OpenRouter, DeepSeek, Mistral, xAI, Together, Cerebras
  and local Ollama / LM Studio / vLLM. Presets carry the base URL, key variable and capability flags; anything
  else is added in `MODEL_PROVIDERS_JSON` (custom providers may read only `*_API_KEY` variables).
- **Capabilities are configuration.** Services differ, so `json_mode` (`json_schema` → `response_format`,
  `json_object`, or `none` = schema in the prompt), `reasoning_effort` (sent only where enabled) and
  `max_tokens_param` are per provider. Defaults are conservative. Callers validate structured output anyway
  (`orchestration/schemas.py`), and a leading `<think>` block from reasoning models is stripped.
- **Routing.** Breaker state and chains are keyed by spec. After the tier step-down chain the router tries
  `MODEL_FALLBACKS`. An auth failure (missing or rejected key) moves on to a candidate on *another* provider; other
  non-retryable errors stop, as before. Every attempt records `provider`, `model_id`, tokens, cost, duration and
  error in `model_usage`.
- **Cost.** Every paid model needs a price (`MODEL_PRICING_JSON`, keyed by spec or bare id) or startup fails.
  Local providers and OpenRouter `:free` variants cost 0 automatically. A free *tier* of a paid API is declared
  with price 0. A response without usage is estimated, never recorded as free.
- **Hermes stays Anthropic-only** (it speaks the Messages API, ADR-002). It serves only tiers and overrides that
  resolve to Anthropic. Other agents run on the direct runtime, without Hermes tools. With no Anthropic tier,
  Hermes is off.
- **Not allowed:** subscription or session credentials of any vendor (Claude Pro, ChatGPT Plus, ...). Only API
  keys from each provider's developer console.
- Free tiers have tight rate limits, and some providers' free-tier terms let them use prompts to improve their
  models. Check the terms before sending company data. Local inference keeps data on the server.
