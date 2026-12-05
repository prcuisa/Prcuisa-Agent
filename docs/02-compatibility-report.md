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
| Hermes 0.19.0 | `run_agent.AIAgent`, `hermes_constants.set_hermes_home_override` | Import + signature inspection | Adapter buildable; live run needs API key |
| Anthropic Messages API | `AsyncAnthropic.messages.create` | Code path + fake transport tests | **Blocked: no API key** |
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
3. Hermes `terminal`/`code_execution` toolsets run real commands. They are only enabled for Atlas, inside the
   worker container's sandboxed workspace, and never with host mounts.
