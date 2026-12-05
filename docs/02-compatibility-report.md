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
| Telegram Bot API | `setWebhook` (with `secret_token`, `allowed_updates`, `drop_pending_updates`), `getMe`, `getWebhookInfo`, `sendMessage` (4096-char limit), `getFile` | Payload-level tests | **Blocked: no bot tokens** |
| Supabase Postgres | Standard Postgres 15+; RLS; `auth.uid()`; `auth.jwt()` | Local PG16 with auth shim | Cloud project **blocked** |
| Supabase Auth (MFA/TOTP, `aal` claim) | JWT verification in API (HS256 legacy secret or JWKS) | Unit tests with locally signed JWTs | Cloud **blocked** |
| Redis 7 | Streams, `SET NX EX`, token bucket via Lua | Local redis-server | OK |
| n8n | Outbound webhooks signed with HMAC; health via `/healthz` | Client + tests with mock server | **Blocked: no instance URL / secret** |
| Docker Engine / Compose | Compose spec v2 | Local daemon | OK |

## Known risks
1. Hermes is a fast-moving project (11 releases visible on PyPI). The adapter isolates it and a contract test pins
   the constructor arguments we use, so an upgrade fails loudly in CI rather than in production.
2. Hermes' `anthropic==0.87.0` pin holds the SDK back. Newer API features (beyond plain Messages) are not used.
3. Hermes `terminal`/`code_execution` toolsets run real commands. Only Atlas may declare them, and they stay
   **disabled** (`HERMES_ALLOW_WORKSPACE_TOOLS=false`) until the Phase 6 sandbox exists. Pixel's toolsets were removed.
4. Hermes defaults that are unsafe for a server, each overridden and tested (ADR-002): all tools when
   `enabled_toolsets=None`, auto-approved dangerous commands, OpenRouter/Nous auxiliary calls, request dumps on disk,
   and conversation previews in a process-wide log.
5. Budget checks are not atomic across concurrent runs. Two runs that start together can each pass the check and
   overshoot by at most one worst-case reservation each. A Postgres advisory-lock reservation is planned for Phase 4.
6. The Anthropic SDK 0.87 beta response type lacks `stop_details`, so the refusal category is read from `model_extra`.
