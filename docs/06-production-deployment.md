# Production deployment guide

**Production deployment requires the CEO's explicit authorization** (ADR-011). Follow the steps in order. Each
step ends with a check. Nothing here has run against the real VPS, Supabase project or Cloudflare zone yet:
those credentials do not exist. Steps marked _(unverified)_ depend on them.

Target: Ubuntu 24.04 LTS VPS, Docker Engine + Compose, nginx (in Docker), Cloudflare in front, Supabase Cloud,
optional self-hosted n8n.

```
Internet ─► Cloudflare (proxied DNS, WAF, TLS) ─► VPS :443 (Cloudflare IPs only)
             └─ nginx ─► api:8000         api.prcuisa.com     /telegram/webhook/* (Telegram IPs), /health/{live,summary}
                      ├► dashboard:3000   agents.prcuisa.com  Agent Studio (Supabase Auth + MFA)
                      ├► api:8000         status.prcuisa.com  component states only
                      └► n8n:5678         n8n.prcuisa.com     optional profile, behind Cloudflare Access
             worker ─► model providers (Anthropic and/or others, ADR-018), Telegram Bot API, Supabase; redis internal-only
```

## 0. Before you start

You need everything in [04-credentials-checklist.md](04-credentials-checklist.md) and the CEO's decisions on
budgets and the model mapping. Harden the server first: [08-vps-hardening.md](08-vps-hardening.md).

## 1. Supabase project _(unverified)_

1. Create the project (region close to the VPS, e.g. Singapore). Keep the database password in a password
   manager.
2. **Authentication → Providers:** keep Email enabled and **disable public sign-ups**. Accounts are created by
   an administrator. **Authentication → Multi-Factor:** enable TOTP.
3. **Apply the migrations.** Use the **session pooler** connection string (Connect → Session pooler, port
   5432, IPv4). The direct `db.<ref>.supabase.co` host is IPv6-only unless you buy the IPv4 add-on, and Docker's
   default network has no IPv6.
   ```bash
   MIGRATE_DATABASE_URL='postgresql://postgres.<ref>:<password>@aws-0-<region>.pooler.supabase.com:5432/postgres' \
     infra/scripts/migrate.sh --dry-run        # lists what will run
   MIGRATE_DATABASE_URL='...' infra/scripts/migrate.sh --yes
   ```
   Each file runs in its own transaction and is recorded in `prcuisa_meta.applied_migrations`. Re-running is a
   no-op. Do **not** apply `supabase/test/`, because Supabase provides that itself.
4. Create the CEO's account (Authentication → Users → Add user). The CEO signs in once and enrols TOTP. Then
   link the account to the organization (after step 3 of section 4, or from any machine with `DATABASE_URL`):
   ```bash
   docker compose -f infra/compose.yaml run --rm api python -m app.cli.members add --email <ceo email> --role owner --telegram-id <id>
   ```
5. Note for `infra/.env`: the project URL, the **publishable** (anon) key, the JWKS URL
   (`https://<ref>.supabase.co/auth/v1/.well-known/jwks.json`) and the **session pooler** string (port 5432) for
   `DATABASE_URL`. The transaction pooler (port 6543) also works: the backend then turns asyncpg's statement
   cache off automatically, because that pooler cannot keep prepared statements. **Never put the service-role / secret key in any `NEXT_PUBLIC_*` variable.** The preflight
   fails if you do.

Check: `MIGRATE_DATABASE_URL=... infra/scripts/migrate.sh --dry-run` prints `0 pending`.

## 2. Cloudflare _(unverified)_

1. DNS: `A` records for `api`, `agents`, `status` (and `n8n` if used) pointing at the VPS. Set all of them to
   **Proxied** (orange cloud).
2. SSL/TLS: mode **Full (strict)**. Create an **Origin Certificate** for `*.prcuisa.com, prcuisa.com`. Save the
   certificate as `infra/certs/origin.pem` and the key as `infra/certs/origin.key` (`chmod 600`, never in Git).
3. Turn on **Always Use HTTPS**. For `n8n.prcuisa.com`, create a **Cloudflare Access** application that allows
   only the CEO's email, in addition to n8n's own login.
4. Telegram must still reach `api.prcuisa.com/telegram/webhook/*`. Do not put that path behind Access or a
   challenge. nginx admits only Telegram's ranges there, using the real client IP restored from Cloudflare.

Check: `curl -sI https://status.prcuisa.com` shows a Cloudflare `server` header (after deploy).

## 3. Server layout

```bash
sudo mkdir -p /srv/prcuisa && sudo chown prcuisa:prcuisa /srv/prcuisa
sudo -u prcuisa git clone <repository> /srv/prcuisa && cd /srv/prcuisa
git checkout <release commit or tag approved by the CEO>
cp infra/.env.example infra/.env && chmod 600 infra/.env && $EDITOR infra/.env
infra/scripts/update-cloudflare-ips.sh        # refresh nginx/cloudflare-realip.conf, review: git diff
```

Generate the secrets on the server: `openssl rand -hex 32` for `REDIS_PASSWORD`, each
`TELEGRAM_WEBHOOK_SECRET_*`, `N8N_WEBHOOK_SECRET` and `N8N_ENCRYPTION_KEY`. Never paste them into chat or
tickets.

## 4. Deploy

```bash
infra/scripts/deploy.sh production --confirm-production [--n8n]
```

What it does, in order (any failure stops it before running containers are touched, except the last step,
which rolls back):

1. Refuses without `--confirm-production`, without a terminal, with a world-readable `infra/.env`, or with
   uncommitted changes. Asks you to type the version (the git commit).
2. Validates the Compose configuration, builds `prcuisa/backend:<commit>` and `prcuisa/dashboard:<commit>`.
   The dashboard bakes in the public Supabase values.
3. Runs `python -m app.cli.preflight --check-db` **inside the new backend image**. It checks the configuration
   (production mode, MFA, CORS, key formats, no placeholders, no service key in the browser, all ten bots,
   budgets, workspace tools off) and that the database has every migration and the organization row. Values are
   never printed.
4. `docker compose up -d`, then waits for `api` and `dashboard` to be healthy, `/health/summary` to answer, and
   the worker to stay up. On failure it redeploys the previous version and verifies that too.

State is kept in `infra/.deploy/` (`current-production`, `previous-production`, `history.tsv`).
**Rollback** to the previous version: `infra/scripts/deploy.sh production --confirm-production --version <tag> --no-build`.

Check: `curl -s https://status.prcuisa.com` → `{"status":"ok", ...}` once every component is configured.

## 5. Telegram _(unverified)_

```bash
docker compose -f infra/compose.yaml exec api python -m app.cli.telegram_setup --check     # getMe/getWebhookInfo only
docker compose -f infra/compose.yaml exec api python -m app.cli.telegram_setup --register --yes
```

`--register` sets each bot's webhook to `PUBLIC_API_BASE_URL/telegram/webhook/<agent>` with its secret, and its
command menu. Then the CEO presses **Start** in each bot (a bot cannot message a user first) and sends
`/status` to Arthur.

## 6. Live verification _(unverified)_

1. `docker compose -f infra/compose.yaml exec api python -m app.cli.live_check --yes`: one real call per tier
   and fallback, each on its own provider, printing model, tokens, cost and latency (add `--hermes` for one Hermes
   turn, which needs an Anthropic tier). It costs a few cents, or nothing on free and local models.
2. The critical scenario, for real: the CEO sends Arthur *"Research an AI SaaS opportunity for Indonesian SMEs
   and prepare an MVP proposal."* Expect an acknowledgement, then the final proposal. In the studio, **Tasks**
   shows the tree (Athena → Nova → Ledger + Pixel) and **System Health** shows no open alerts. The audit log
   holds every step. (The same flow is automated with a scripted model in
   `backend/tests/test_critical_scenario.py`.)
3. Enable the schedules the CEO wants in **Workflows** (all are disabled after the seed).

## 7. Backups

Supabase's own daily backups are the first line. Add the independent copy (ADR-014) on the VPS:

```bash
sudo apt-get install -y postgresql-client gnupg   # pg_dump must be >= the Supabase server's major version (PGDG if needed)
sudo install -d -o prcuisa -g prcuisa -m 700 /var/backups/prcuisa /etc/prcuisa
sudo -u prcuisa install -m 600 /dev/null /etc/prcuisa/backup.env   # BACKUP_DATABASE_URL (session pooler, :5432), BACKUP_DIR, ...
sudo cp infra/systemd/prcuisa-backup.{service,timer} /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now prcuisa-backup.timer
sudo systemctl start prcuisa-backup.service && journalctl -u prcuisa-backup -n 20
```

Copy the backups off the server (encrypted with `BACKUP_GPG_RECIPIENT`). Test a restore every quarter into a
scratch database: [07-operations-runbook.md](07-operations-runbook.md#restore).

## 8. Monitoring

* **In the app:** the worker evaluates alert rules every minute (model errors, Telegram delivery, failed tasks
  and schedules, queue stall and backlog, cost thresholds, model availability, unclean worker restarts). It
  messages the CEO through Arthur and lists alerts in **System Health**. Thresholds: `ALERT_*` in `infra/.env`.
* **Outside the app:** an alert system running on the same server cannot report the server being down. Point an
  external uptime monitor (Cloudflare Health Checks, UptimeRobot, ...) at `https://status.prcuisa.com`
  (expects HTTP 200; 503 means database or Redis is down) and at `https://api.prcuisa.com/health/live`.
* **Host:** disk, memory and CPU are not collected by the app. See the runbook for the checks and set up your
  VPS provider's alerts for disk > 80 %.

## 9. n8n (optional)

Deploy with `--n8n` (needs `N8N_ENCRYPTION_KEY`; back it up, because losing it makes stored n8n credentials
unreadable). Open `https://n8n.prcuisa.com` straight away and create the owner account. Set
`N8N_BASE_URL=http://n8n:5678` and `N8N_WEBHOOK_SECRET` so the backend can reach it over the private network.
**System Health** then shows n8n's `/healthz`. No agent triggers n8n workflows yet.
