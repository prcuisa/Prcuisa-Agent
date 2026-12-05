# Operations runbook

All commands run from `/srv/prcuisa` on the VPS. `dc` below means `docker compose -f infra/compose.yaml`
(add `--profile n8n` if n8n is deployed). Never paste secrets into chat, tickets or logs.

## Daily (5 minutes)

1. Read Arthur's 20:00 CEO summary in Telegram (when that schedule is enabled).
2. Studio → **System Health**: every component is ok and there are no open alerts.
3. Studio → **Cost Center**: today's spend against the budget.
4. `journalctl -u prcuisa-backup -n 5`: last night's backup succeeded.

## Where to look

| Need | Command |
|---|---|
| Container state | `dc ps` |
| Logs (JSON, one line per event) | `dc logs --since 1h api worker` · `dc logs -f worker \| grep '"level": "error"'` |
| One request across services | search the `request_id` from the `x-request-id` response header |
| Full health report (internal) | `dc exec api python -c "import urllib.request as u; print(u.urlopen('http://127.0.0.1:8000/health').read().decode())"` |
| Configuration check | `docker run --rm --env-file infra/.env prcuisa/backend:$(cat infra/.deploy/current-production) python -m app.cli.preflight --check-db` |
| Deploy history | `cat infra/.deploy/history.tsv` |
| Disk / memory | `df -h / /var/lib/docker` · `free -m` · `docker system df` |

Logs rotate at 10 MB × 5 files per container (`x-logging` in compose.yaml). By design, log lines carry no
message text, tokens or keys (the Telegram and Hermes paths have tests for this). Report any line that does.

## Alerts and what to do

Alerts come from the worker's monitor (`ALERT_*` thresholds). Each alert is sent to the CEO once, again after
`ALERT_RENOTIFY_HOURS`, at once on escalation to critical, and as "✅ Resolved" when the condition clears.

| Alert key | Meaning | First actions |
|---|---|---|
| `model.errors` | Failed model calls in 15 min | Studio → Cost Center / `model_usage` rows with `success = false`, their `provider` and `error`; `dc logs worker \| grep model_`. Check that provider's status page, spend limit and key. 401 → rotate the key. 429 → lower `WORKER_CONCURRENCY`, or add a `MODEL_FALLBACKS` entry on another provider (free tiers hit rate limits quickly) |
| `runtime.circuit_open` | The router stopped calling a model after repeated failures | Same as above; the circuit retries by itself |
| `telegram.delivery` | Bot API sends failing | `dc exec api python -m app.cli.telegram_setup --check`. A revoked token → new token in `.env`, redeploy. The CEO must have pressed Start |
| `tasks.failed` | Several tasks FAILED in an hour | Studio → Tasks → filter FAILED → read `error`. Retry from the task page when the cause is fixed |
| `schedules.errors` | An enabled schedule's last run errored | Studio → Workflows: `last_error`. An invalid cron disables the job itself |
| `queue.stalled` | A task has waited in QUEUED too long | Is the worker running? `dc ps worker`, `dc logs worker`. Restart: `dc restart worker` |
| `queue.backlog` | Many unprocessed or unacknowledged queue messages | Worker down, or too slow (`WORKER_CONCURRENCY`); pending messages are reclaimed after `WORKER_RECLAIM_IDLE_S` |
| `cost.org_daily` / `cost.org_monthly` | Spend ≥ 80 % (warning) or ≥ 100 % (critical) of the budget | At 100 % new model calls are refused until the period resets. Raising the budget is the CEO's decision (`ORG_*_BUDGET_USD`, redeploy) |
| `cost.agent_daily:<agent>` | An agent hit its daily budget | Studio → Employees → agent → budget (MFA required). Check why it spent so much first |
| `event.worker_restart` | A worker restarted without a clean stop (crash, OOM kill) | `dc logs --since 2h worker`, `dmesg \| grep -i oom`, `docker inspect prcuisa-worker-1 --format '{{.RestartCount}}'` |

If the app itself is down, the external uptime monitor on `status.prcuisa.com` is what alerts you.

## Incidents

**API unhealthy / site down.** `dc ps` → `dc logs --since 15m api`. A failing deploy rolls back by itself. For a
manual rollback: `infra/scripts/deploy.sh production --confirm-production --version "$(cat infra/.deploy/previous-production)" --no-build`.

**Database unreachable** (`status` 503, `database: down`). Check status.supabase.com, the project's pause state
and connection limits (Supabase → Reports). The app recovers by itself when the database returns. Tasks stay in
Postgres and nothing is lost from the queue.

**Redis down.** `dc ps redis`, `dc logs redis`. Queue data persists in the `redis_data` volume (AOF). While Redis
is unreachable, webhooks cannot be queued (Telegram retries undelivered updates) and the API rate limiter
cannot count. Restart Redis first: `dc restart redis`.

**Suspected key leak.** Rotate immediately at the source (the model provider's console, @BotFather `/revoke`, Supabase, n8n).
Update `infra/.env`, redeploy, then `telegram_setup --register --yes` for any new bot token. Check `audit_logs`
and Console usage for misuse.

**Prompt-injection or misbehaving agent.** Studio → Employees → agent → **Pause** (MFA). Paused agents get no new
work. Running tasks can be cancelled from the task page. Approvals cannot be bypassed: every external action
needs the CEO's `/approve`.

## Restore

Never restore into the production database without the CEO's explicit go-ahead; it is destructive.

```bash
# 1. Into a scratch database first (a new Supabase project, or local Postgres + supabase/test shim):
RESTORE_DATABASE_URL='postgresql://...scratch...' infra/scripts/restore.sh /var/backups/prcuisa/<timestamp> --yes --with-auth-users
# 2. Verify: row counts are compared with the manifest automatically; then point a local stack at it and look.
# 3. Production recovery: prefer Supabase's own point-in-time restore. Use restore.sh into a NEW project, then
#    switch DATABASE_URL and redeploy.
```

`restore.sh` refuses a non-empty target, verifies checksums, runs in one transaction and re-applies the original
grants (Supabase default privileges would otherwise open every table to the API roles; ADR-014).

## Routine maintenance

| When | Task |
|---|---|
| Monthly | `infra/scripts/update-cloudflare-ips.sh`, review `git diff`, `dc exec nginx nginx -s reload` |
| Monthly | `sudo apt update && sudo apt upgrade` (unattended-upgrades covers security fixes); `docker image prune` |
| Quarterly | Restore test into a scratch database; rotate `REDIS_PASSWORD` and webhook secrets |
| Per release | Migrations first (`infra/scripts/migrate.sh --dry-run`, then `--yes`), then `deploy.sh` |

Pinned image updates (Redis, nginx, n8n, Python, Node) go through a normal commit: change the tag **and** digest,
run the test suite and the local stack, then deploy.

## n8n webhook signature (for workflow authors)

Requests from the backend carry `X-PRCUISA-Timestamp` and `X-PRCUISA-Signature: sha256=<hex>`, where the
signature is HMAC-SHA256 with `N8N_WEBHOOK_SECRET` over `"<timestamp>.<raw body>"`. The receiving workflow must
recompute it **over the raw request body**, compare in constant time, and reject timestamps older than 300 s.
`app.integrations.n8n.verify()` is the reference implementation. Test the n8n-side check with the first real
workflow: no workflow exists yet, so it has not been verified inside n8n.
