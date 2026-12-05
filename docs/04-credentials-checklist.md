# E. Missing Credentials Checklist

Nothing below exists yet. Put values only in the server's `.env` (never in Git, never in chat).

| # | Variable(s) | Needed for | Where to get it | Blocks |
|---|---|---|---|---|
| 1 | At least one model provider key: `ANTHROPIC_API_KEY` (Claude, also required for Hermes tool runs) and/or `OPENAI_API_KEY`, `GEMINI_API_KEY`, `GROQ_API_KEY`, `OPENROUTER_API_KEY`, `DEEPSEEK_API_KEY`, `MISTRAL_API_KEY`, `XAI_API_KEY`, `TOGETHER_API_KEY`, `CEREBRAS_API_KEY`. None for local Ollama / LM Studio | Agent inference (ADR-018) | Each provider's developer console → API keys (Claude Console: separate workspace with a spend limit). Never subscription credentials | Live inference, Hermes live run, E2E with real model |
| 2 | `TELEGRAM_BOT_TOKEN_ARTHUR` … `TELEGRAM_BOT_TOKEN_LEDGER` (10) | Ten bots | @BotFather → `/newbot`, one per agent | Phase 3 live tests |
| 3 | `TELEGRAM_WEBHOOK_SECRET_<AGENT>` (10) | Webhook verification | Generate: `openssl rand -hex 32` (we require 32-256 chars of `A-Za-z0-9_-`) | Webhook registration |
| 4 | `TELEGRAM_CEO_USER_ID` | Allowlist / admin commands | Your numeric Telegram user ID (from @userinfobot, or send `/whoami` to a bot after setting it temporarily) | Access control in production |
| 5 | `SUPABASE_URL`, `SUPABASE_ANON_KEY` (publishable), `SUPABASE_SERVICE_ROLE_KEY` (secret), `SUPABASE_JWT_SECRET` or JWKS URL, `DATABASE_URL` | DB, Auth, dashboard | Supabase project settings | Cloud DB, dashboard login |
| 6 | `N8N_BASE_URL`, `N8N_WEBHOOK_SECRET`, `N8N_ENCRYPTION_KEY` (self-hosted profile) | Automation | Generate (`openssl rand -hex 32`); `N8N_BASE_URL=http://n8n:5678` when self-hosted | n8n integration |
| 7 | VPS SSH access, Cloudflare zone access, Cloudflare **Origin Certificate** (`infra/certs/origin.pem` + `.key`) | Deployment | Your VPS provider / Cloudflare dashboard | Phase 7 deploy |
| 7b | External uptime monitor account (Cloudflare Health Checks, UptimeRobot, ...) | Alerting when the whole stack is down | Provider of your choice | Outside-in monitoring |
| 8 | `BACKUP_ENCRYPTION_PASSPHRASE` (or age public key) + off-site bucket credentials | Encrypted backups | Generate / your storage provider | Backup verification on VPS |
| 9 | GitHub token (fine-grained, repo-scoped) for Atlas | Atlas PR workflow | GitHub settings | Atlas GitHub tools |

Decisions needed from the CEO (not secrets):
- Daily and monthly AI budget (USD) — total and per agent.
- Final tier → model mapping, including which providers (paid, free tier, local), the fallbacks, and prices for
  non-Claude models (ADR-003 table is a recommendation; ADR-018 for other providers).
- Domain DNS: confirm `agents.`, `api.`, `n8n.`, `status.prcuisa.com` point to the VPS through Cloudflare.
