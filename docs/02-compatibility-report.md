# C. Dependency & Integration Compatibility Report

## Backend (Python 3.13, locked with uv: `backend/uv.lock`)
| Package | Pin | Why this version |
|---|---|---|
| hermes-agent | 0.19.0 | Latest on PyPI; optional extra `hermes` |
| anthropic | 0.87.0 | Exact pin required by Hermes 0.19.0 (ADR-004) |
| fastapi | 0.124.4 | Hermes allows `<1` |
| uvicorn[standard] | 0.38.0 | |
| pydantic | 2.13.4 | Exact pin shared with Hermes |
| httpx | 0.28.1 | Exact pin shared with Hermes |
| pyyaml | 6.0.3 | Exact pin shared with Hermes |
| pyjwt[crypto] | 2.13.0 | Exact pin shared with Hermes; verifies Supabase JWTs |
| asyncpg | 0.31.0 | Parameterized queries only |
| redis | 7.1.0 | Streams + consumer groups |
| structlog | 25.5.0 | JSON logs |

Result: `uv lock` resolved 76 packages with no conflicts; `uv sync --extra hermes` installed; `from run_agent import
AIAgent` succeeds.

## Integrations
| Integration | Interface used | Verified here | Status |
|---|---|---|---|
| Hermes 0.19.0 | `run_agent.AIAgent`, `hermes_constants.set_hermes_home_override` | Contract test. Real Hermes turns against a local fake Anthropic server (JSON + SSE): in tests, through the runner with Postgres, and inside the hardened container | Works end to end against the fake server. **Live run blocked: no API key** |
| Anthropic Messages API | `AsyncAnthropic.beta.messages.create` (server-side fallbacks beta, `output_config.effort`) | Provider tests against the fake server: error mapping, refusals, usage | **Blocked: no API key.** Run `python -m app.cli.live_check --yes --hermes` once a key exists |
| OpenAI-compatible Chat Completions (OpenAI, Gemini, Groq, OpenRouter, DeepSeek, Mistral, xAI, Together, Cerebras, Ollama, LM Studio, vLLM) | `POST {base_url}/chat/completions`: `messages` (system first), `max_tokens` / `max_completion_tokens`, `response_format` (`json_schema` / `json_object`), `reasoning_effort`; response `choices[0].message`, `finish_reason`, `usage` (`prompt_tokens_details.cached_tokens`) | Mock HTTP transport: request shape per JSON mode, usage, refusals, `<think>` stripping, error mapping (429 + Retry-After, 401/403, 4xx, 5xx, error-in-200, timeouts). One run over real HTTP against a local stub server. Router tests across providers with fallbacks | **No live call to any vendor: no keys.** Per-provider capability flags are defaults from public docs, not verified live. Run `live_check --yes` once a key exists |
| Telegram Bot API | `setWebhook` (`secret_token`, `allowed_updates=["message"]`, `drop_pending_updates`, `max_connections`), `deleteWebhook`, `getMe`, `getWebhookInfo`, `setMyCommands`, `sendMessage` (plain text, `reply_parameters`, `link_preview_options`), `sendChatAction` | Fake Bot API server: client, gateway and onboarding CLI tests. Webhook path tested through Nginx in the local stack | Works against the fake server. **Live blocked: no bot tokens.** Run `python -m app.cli.telegram_setup --check` once tokens exist |
| Supabase Postgres | Standard Postgres 15+; RLS; `auth.uid()`; `auth.jwt()` | Local PG16 with auth shim | Cloud project **blocked** |
| Supabase Auth (MFA/TOTP, `aal` claim) | JWT verification in API (HS256 legacy secret or JWKS). Dashboard uses `@supabase/ssr` (`signInWithPassword`, `getUser`, `getClaims`, `mfa.getAuthenticatorAssuranceLevel`) | API tests with locally signed JWTs. Playwright E2E against a fake GoTrue server (password grant, refresh, `/user`) issuing HS256 tokens | Cloud **blocked**. The asymmetric (JWKS) path is unit-tested only |
| Redis 7 | Streams + consumer groups (`XADD`, `XREADGROUP`, `XACK`, `XAUTOCLAIM`), token bucket via Lua | Local redis-server; worker verified in the Compose stack | OK |
| n8n | Outbound webhooks signed with HMAC; health via `/healthz` | Client + tests with mock server | **Blocked: no instance URL / secret** |
| Docker Engine / Compose | Compose spec v2 | Local daemon | OK |

## Known risks
1. Hermes is a fast-moving project (11 releases visible on PyPI). The adapter isolates it and a contract test pins
   the constructor arguments we use, so an upgrade fails loudly in CI rather than in production.
2. Hermes' `anthropic==0.87.0` pin holds the SDK back. Newer API features (beyond plain Messages) are not used.
3. Hermes `terminal`/`code_execution` toolsets run real commands. Only Atlas may declare them, and they stay
   **disabled** (`HERMES_ALLOW_WORKSPACE_TOOLS=false`). The sandbox is deferred (ADR-012). Pixel's toolsets were removed.
4. Hermes defaults that are unsafe for a server, each overridden and tested (ADR-002): all tools when
   `enabled_toolsets=None`, auto-approved dangerous commands, OpenRouter/Nous auxiliary calls, request dumps on disk,
   and conversation previews in a process-wide log.
5. ~~Budget checks are not atomic across concurrent runs.~~ Resolved in Phase 6: atomic reservations (ADR-013).
   Remaining edge: a reservation expires after 20 min, so a run longer than that is no longer counted while it runs.
6. The Anthropic SDK 0.87 beta response type lacks `stop_details`, so the refusal category is read from `model_extra`.
7. Telegram updates go through the Redis worker. Delivery is at least once, and an update that has already been
   processed is skipped. If one turn runs longer than `WORKER_RECLAIM_IDLE_S` (20 min by default), a second worker
   could reclaim and repeat it. Without Redis, the gateway falls back to in-process handling.
10. The dashboard's realtime stream polls Postgres every 2 s per open tab. Fine for a few operators; move to
   LISTEN/NOTIFY or Supabase Realtime if the audience grows.
9. Structured outputs (`output_config.format`) are tested only against the fake Anthropic transport (the request
   shape). The live check with a real key is still pending.
8. ~~Nginx does not restrict `/telegram/webhook/` to Telegram's IP ranges.~~ Done in Phase 7: real client IPs are
   restored from Cloudflare (`cloudflare-realip.conf`, generated from cloudflare.com/ips) and the webhook path
   admits only 149.154.160.0/20 and 91.108.4.0/22. Tested locally: other sources get 403. The per-bot secret
   remains the primary control.
11. Restoring a dump into a Supabase project re-grants `ALL` on every table to `anon`/`authenticated` through
   default privileges. `restore.sh` revokes and re-applies the dump's ACLs (ADR-014); never restore with plain
   `pg_restore` into a Supabase database.
12. n8n 3.4.4 (pinned by digest) was verified locally: it starts with a read-only root filesystem and all
   capabilities dropped, and `/healthz` returns `{"status":"ok"}`; our client's health check passes against it. It
   needs `N8N_LISTEN_ADDRESS=0.0.0.0` where IPv6 is unavailable, and refuses to start if `N8N_ENCRYPTION_KEY`
   differs from the key stored in its volume. Webhook signature verification inside an n8n workflow is not tested
   (no workflow exists).
13. Supabase: the direct database host is IPv6-only by default and the transaction pooler (6543) cannot keep
   prepared statements. Use the session pooler; the backend disables asyncpg's statement cache on port 6543.
   Applying the migrations to a real Supabase project has not been done yet (no project).
14. Multi-provider (ADR-018): the presets' capability flags (structured-output mode, `reasoning_effort`,
   `max_completion_tokens`) follow each provider's public documentation and have not been checked live. Support
   also varies per *model* on gateways like OpenRouter and Groq. If a model rejects a field, change its provider's
   `json_mode` / `reasoning_effort` in `MODEL_PROVIDERS_JSON`. Free tiers are rate-limited, and their terms may
   allow training on prompts.
