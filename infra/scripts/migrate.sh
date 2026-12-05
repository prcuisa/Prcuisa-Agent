#!/usr/bin/env bash
# Applies supabase/migrations/*.sql in order, each in its own transaction, recording what ran in
# prcuisa_meta.applied_migrations (a private schema: not exposed by the Supabase API). Safe to re-run.
#
#   MIGRATE_DATABASE_URL='postgresql://postgres.<ref>:<pw>@<host>:5432/postgres' infra/scripts/migrate.sh --yes [--dry-run]
#
# Use the session pooler (port 5432, IPv4) or the direct connection, not the transaction pooler (6543). psql 15+. The test shim
# (supabase/test/) is never applied here: Supabase provides auth.users, auth.uid() and the API roles itself.
# A file that was already applied but has changed since is reported and stops the run (migrations are append-only).
set -euo pipefail
umask 077
DIR="$(cd "$(dirname "$0")/../../supabase/migrations" && pwd)"
YES=0 DRY=0
for a in "$@"; do
  case "$a" in --yes) YES=1 ;; --dry-run) DRY=1 ;; *) echo "unknown option: $a" >&2; exit 2 ;; esac
done
: "${MIGRATE_DATABASE_URL:?set MIGRATE_DATABASE_URL (direct connection string)}"
[ "$YES" = 1 ] || [ "$DRY" = 1 ] || { echo "migrate: changes the database schema; re-run with --yes (or --dry-run)" >&2; exit 2; }
command -v psql >/dev/null || { echo "migrate: psql not found" >&2; exit 1; }
export PGOPTIONS="-c client_min_messages=warning"
q() { psql "$MIGRATE_DATABASE_URL" -X -q -v ON_ERROR_STOP=1 -At "$@"; }

q -c "CREATE SCHEMA IF NOT EXISTS prcuisa_meta;
      REVOKE ALL ON SCHEMA prcuisa_meta FROM PUBLIC;
      CREATE TABLE IF NOT EXISTS prcuisa_meta.applied_migrations (
        version text PRIMARY KEY, name text NOT NULL, sha256 text NOT NULL, applied_at timestamptz NOT NULL DEFAULT now());" \
  >/dev/null 2>&1 || { echo "migrate: cannot connect or create prcuisa_meta (connection string? privileges?)" >&2; exit 1; }

applied=0 skipped=0
for f in "$DIR"/*.sql; do
  base=$(basename "$f" .sql); version=${base%%_*}; name=${base#*_}
  sum=$(sha256sum "$f" | cut -d' ' -f1)
  have=$(q -c "SELECT sha256 FROM prcuisa_meta.applied_migrations WHERE version = '$version'")
  if [ -n "$have" ]; then
    [ "$have" = "$sum" ] || { echo "migrate: $base was applied but has CHANGED since; write a new migration instead" >&2; exit 1; }
    skipped=$((skipped + 1)); continue
  fi
  if [ "$DRY" = 1 ]; then echo "would apply $base"; applied=$((applied + 1)); continue; fi
  echo "applying $base"
  { echo "BEGIN;"; cat "$f"; echo;
    echo "INSERT INTO prcuisa_meta.applied_migrations (version, name, sha256) VALUES ('$version', '$name', '$sum');"
    echo "COMMIT;"; } | q >/dev/null
  applied=$((applied + 1))
done
echo "migrate: $applied $( [ "$DRY" = 1 ] && echo 'pending' || echo 'applied' ), $skipped already applied"
