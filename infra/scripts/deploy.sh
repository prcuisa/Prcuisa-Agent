#!/usr/bin/env bash
# Deploys the stack with Docker Compose, verifies it, and rolls back to the previous version if verification fails.
#
#   infra/scripts/deploy.sh local      [--version TAG] [--no-build] [--n8n]
#   infra/scripts/deploy.sh production --confirm-production [--version TAG] [--no-build] [--n8n]
#
# production: needs the CEO's explicit authorization (ADR-011). The flag alone is not enough: the script also asks
# you to type the version on a terminal. It refuses a dirty git tree, runs the preflight (configuration + database
# migrations) inside the new backend image BEFORE touching running containers, and never prints secret values.
# Migrations are applied separately first (infra/scripts/migrate.sh), see docs/06-production-deployment.md.
set -euo pipefail

INFRA="$(cd "$(dirname "$0")/.." && pwd)"
REPO="$(cd "$INFRA/.." && pwd)"
STATE="$INFRA/.deploy"
TARGET="${1:-}"; shift || true
VERSION="" BUILD=1 N8N=0 CONFIRM=0 HEALTH_TIMEOUT="${DEPLOY_HEALTH_TIMEOUT:-180}"
while [ $# -gt 0 ]; do
  case "$1" in
    --version) VERSION="$2"; shift 2 ;;
    --no-build) BUILD=0; shift ;;
    --n8n) N8N=1; shift ;;
    --confirm-production) CONFIRM=1; shift ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done

say() { printf '\n==> %s\n' "$*"; }
die() { printf 'deploy: %s\n' "$*" >&2; exit 1; }

case "$TARGET" in
  local) FILES=(-f "$INFRA/compose.yaml" -f "$INFRA/compose.local.yaml") ;;
  production) FILES=(-f "$INFRA/compose.yaml") ;;
  *) echo "usage: $0 local|production [--confirm-production] [--version TAG] [--no-build] [--n8n]" >&2; exit 2 ;;
esac
[ "$N8N" = 1 ] && FILES+=(--profile n8n)

command -v docker >/dev/null || die "docker not installed"
docker compose version >/dev/null 2>&1 || die "docker compose v2 not available"
[ -n "$VERSION" ] || VERSION="$(git -C "$REPO" rev-parse --short=12 HEAD 2>/dev/null || echo dev)"
[[ "$VERSION" =~ ^[A-Za-z0-9._-]{1,64}$ ]] || die "invalid version tag: $VERSION"

if [ "$TARGET" = production ]; then
  [ "$CONFIRM" = 1 ] || die "production needs --confirm-production (and the CEO's explicit authorization)"
  [ -f "$INFRA/.env" ] || die "infra/.env missing (copy infra/.env.example, fill it, chmod 600)"
  perms=$(stat -c '%a' "$INFRA/.env")
  [ "${perms: -2}" = "00" ] || die "infra/.env is mode $perms; run: chmod 600 infra/.env"
  if [ -n "$(git -C "$REPO" status --porcelain --untracked-files=no 2>/dev/null)" ]; then
    die "git working tree has uncommitted changes; deploy a committed version"
  fi
  [ -t 0 ] || die "production deploys are interactive: run from a terminal"
  printf 'Deploying version %s to PRODUCTION. Type the version to confirm: ' "$VERSION"
  read -r typed
  [ "$typed" = "$VERSION" ] || die "confirmation did not match; nothing changed"
  # Compose reads NEXT_PUBLIC_* and REDIS_PASSWORD for interpolation from infra/.env automatically.
else
  export REDIS_PASSWORD="${REDIS_PASSWORD:-local-$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')}"
fi
export PRCUISA_VERSION="$VERSION"
mkdir -p "$STATE"
PREVIOUS="$(cat "$STATE/current-$TARGET" 2>/dev/null || true)"

dc() { docker compose -p prcuisa "${FILES[@]}" "$@"; }

say "validating compose configuration"
dc config -q

if [ "$BUILD" = 1 ]; then
  say "building images $VERSION"
  dc build api dashboard
fi
for img in backend dashboard; do
  docker image inspect "prcuisa/$img:$VERSION" >/dev/null 2>&1 || die "image prcuisa/$img:$VERSION not found"
done

if [ "$TARGET" = production ]; then
  say "preflight (inside prcuisa/backend:$VERSION)"
  pf=(python -m app.cli.preflight --check-db)
  [ "$N8N" = 1 ] && pf+=(--n8n)
  docker run --rm --network host --env-file "$INFRA/.env" "prcuisa/backend:$VERSION" "${pf[@]}" \
    || die "preflight failed; nothing changed"
fi

wait_healthy() {
  local deadline=$(( $(date +%s) + HEALTH_TIMEOUT )) svc state
  for svc in api dashboard; do
    while :; do
      state=$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' \
              "$(dc ps -q "$svc" 2>/dev/null | head -1)" 2>/dev/null || echo missing)
      [ "$state" = healthy ] && break
      [ "$(date +%s)" -lt "$deadline" ] || { echo "  $svc: $state" >&2; return 1; }
      sleep 3
    done
    echo "  $svc: healthy"
  done
  local summary
  summary=$(dc exec -T api python -c "import urllib.request as u,sys
try: print(u.urlopen('http://127.0.0.1:8000/health/summary',timeout=5).read().decode())
except Exception as e: print(getattr(e,'read',lambda:b'')().decode() or e); sys.exit(1)") || { echo "  summary: $summary" >&2; return 1; }
  echo "  status: $summary"
  if [ "$TARGET" = production ]; then
    sleep 20     # a worker that cannot start exits and restarts; give it time to show
    state=$(docker inspect -f '{{.State.Status}} {{.RestartCount}}' "$(dc ps -q worker | head -1)" 2>/dev/null || echo missing)
    [ "${state%% *}" = running ] || { echo "  worker: $state" >&2; return 1; }
    echo "  worker: $state"
  fi
}

record() { printf '%s\t%s\t%s\t%s\t%s\n' "$(date -u +%FT%TZ)" "$TARGET" "$1" "$2" "${SUDO_USER:-${USER:-?}}" >> "$STATE/history.tsv"; }

say "starting $VERSION (previous: ${PREVIOUS:-none})"
dc up -d --remove-orphans
say "verifying"
if wait_healthy; then
  echo "$VERSION" > "$STATE/current-$TARGET"
  [ -n "$PREVIOUS" ] && [ "$PREVIOUS" != "$VERSION" ] && echo "$PREVIOUS" > "$STATE/previous-$TARGET"
  record "$VERSION" ok
  say "deployed $VERSION to $TARGET"
  exit 0
fi

record "$VERSION" failed
if [ -n "$PREVIOUS" ] && [ "$PREVIOUS" != "$VERSION" ]; then
  say "verification failed; rolling back to $PREVIOUS"
  export PRCUISA_VERSION="$PREVIOUS"
  dc up -d --remove-orphans
  if wait_healthy; then
    record "$PREVIOUS" rollback-ok
    die "deploy of $VERSION failed; rolled back to $PREVIOUS (healthy). Check: docker compose logs api worker dashboard"
  fi
  record "$PREVIOUS" rollback-failed
  die "deploy of $VERSION failed AND rollback to $PREVIOUS is unhealthy: follow docs/07-operations-runbook.md"
fi
die "deploy of $VERSION failed and there is no previous version to roll back to"
