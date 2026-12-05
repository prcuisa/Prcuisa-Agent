# VPS hardening (Ubuntu 24.04 LTS)

Do this before the first deploy. Each step is standard Ubuntu/Docker administration. None of it has run on the
real VPS yet, because no server access exists.

## 1. Accounts and SSH

```bash
adduser --disabled-password --gecos "" admin && usermod -aG sudo admin       # your login (SSH keys only)
adduser --system --group --home /srv/prcuisa --shell /usr/sbin/nologin prcuisa  # owns the deployment
install -d -m 700 -o admin -g admin /home/admin/.ssh                           # put your public key in authorized_keys
```

`/etc/ssh/sshd_config.d/10-hardening.conf`:

```
PermitRootLogin no
PasswordAuthentication no
KbdInteractiveAuthentication no
PubkeyAuthentication yes
AllowUsers admin
MaxAuthTries 3
X11Forwarding no
```

Run `sshd -t && systemctl reload ssh`. Keep a second session open until you have confirmed you can still log in.

## 2. Firewall: only Cloudflare reaches 80/443

```bash
ufw default deny incoming && ufw default allow outgoing
ufw allow from <your admin IP> to any port 22 proto tcp      # or use your provider's console + a VPN
for ip in $(curl -fsS https://www.cloudflare.com/ips-v4) $(curl -fsS https://www.cloudflare.com/ips-v6); do
  ufw allow proto tcp from "$ip" to any port 80,443
done
ufw enable && ufw status verbose
```

**Docker bypasses ufw for published ports.** Docker writes its own iptables rules, so `ports:` in Compose are
reachable regardless of ufw. Only nginx publishes ports here (80/443). Enforce the Cloudflare-only rule for them
in the `DOCKER-USER` chain as well, or with the provider's network firewall (preferred: it sits in front of the
VM). Redis, the API, the dashboard and n8n publish no ports. Redis also lives on an `internal: true` network with
no route out.

## 3. Updates and basics

```bash
apt update && apt full-upgrade -y
apt install -y unattended-upgrades fail2ban chrony
dpkg-reconfigure -plow unattended-upgrades          # security updates automatically
systemctl enable --now fail2ban chrony              # SSH brute-force protection, time sync (JWT expiry needs it)
timedatectl set-timezone UTC                        # the app handles Asia/Jakarta itself
fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile && echo '/swapfile none swap sw 0 0' >> /etc/fstab
```

## 4. Docker Engine (official repository)

Install from Docker's apt repository (docs.docker.com/engine/install/ubuntu), not the snap. Then
`/etc/docker/daemon.json`:

```json
{
  "log-driver": "json-file",
  "log-opts": { "max-size": "10m", "max-file": "5" },
  "live-restore": true,
  "no-new-privileges": true,
  "icc": false
}
```

Run `systemctl restart docker`. **Do not add `prcuisa` or `admin` to the `docker` group** (it is root-equivalent).
Run deploys with `sudo`. The containers themselves run as non-root users with `cap_drop: [ALL]`,
`no-new-privileges`, read-only root filesystems and memory/CPU/PID limits (compose.yaml).

## 5. Secrets on disk

* `infra/.env`: `chmod 600`, owned by root (deploys run with sudo). `deploy.sh` refuses a group- or
  world-readable file.
* `infra/certs/origin.key`: `chmod 600`. `/etc/prcuisa/backup.env`: `chmod 600`, owned by `prcuisa`.
* Backups: `/var/backups/prcuisa` (mode 700), encrypted with GPG before they leave the host.
* Nothing secret goes in Git (`.gitignore` covers `.env*`, `certs/`, `*.key`, `*.pem`, deploy state).

## 6. What is exposed

| Port / host | Reachable from | Serves |
|---|---|---|
| 22 | admin IP only | SSH (keys only) |
| 80 | Cloudflare | redirect to HTTPS |
| 443 `api.prcuisa.com` | Cloudflare | `/telegram/webhook/*` (Telegram IP ranges only), `/health/live`, `/health/summary`; everything else 404 |
| 443 `agents.prcuisa.com` | Cloudflare | Agent Studio (Supabase Auth, MFA for writes) |
| 443 `status.prcuisa.com` | Cloudflare | component states only |
| 443 `n8n.prcuisa.com` | Cloudflare (+ Access) | n8n editor (optional) |
| anything else | nobody | `444` (connection closed) for unknown hostnames |

Verify after deploying, from outside: `nmap -Pn <vps-ip>` shows 22 filtered (from elsewhere), with 80/443 open
only to Cloudflare. `curl -sk https://<vps-ip>/` gets no response, and
`curl -s https://api.prcuisa.com/api/v1/me` returns 404.
