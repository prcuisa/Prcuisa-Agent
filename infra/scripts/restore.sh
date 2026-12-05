#!/usr/bin/env bash
# Restore a backup made by backup.sh into an EMPTY target database, then verify every table's row count
# against the backup's manifest. Refuses a target that already holds application tables.
#
#   RESTORE_DATABASE_URL  direct connection to the target database
#   usage: restore.sh <backup-dir> --yes [--with-auth-users]
#
# --with-auth-users  also restores auth.users rows (needed when the target project has no users yet, e.g. a
#                    new Supabase project or a scratch database). Without it, the target must already contain
#                    the referenced users.
set -euo pipefail
dir="${1:?usage: restore.sh <backup-dir> --yes [--with-auth-users]}"; shift
yes=0; auth=0
for a in "$@"; do
  case "$a" in --yes) yes=1 ;; --with-auth-users) auth=1 ;; *) echo "unknown option $a" >&2; exit 2 ;; esac
done
: "${RESTORE_DATABASE_URL:?set RESTORE_DATABASE_URL}"
[[ $yes -eq 1 ]] || { echo "refusing without --yes (this writes to the target database)" >&2; exit 2; }

(cd "$dir" && sha256sum --check --quiet SHA256SUMS) || { echo "checksum mismatch: backup is damaged" >&2; exit 1; }

existing="$(psql "$RESTORE_DATABASE_URL" -v ON_ERROR_STOP=1 -Atc \
  "SELECT count(*) FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relkind = 'r'")"
if [[ "$existing" != "0" ]]; then
  echo "refusing: target already has $existing tables in public (restore only into an empty database)" >&2
  exit 1
fi

# One transaction: auth users (optional), the public schema objects and data, then privileges. Supabase's
# default privileges grant the API roles ALL on every table created here, and a dump only carries the source's
# own grants, so all API-role privileges are revoked and exactly the backed-up grants (ACL entries) re-applied.
toc="$(mktemp)"; acl="$(mktemp)"; trap 'rm -f "$toc" "$acl"' EXIT
pg_restore --list "$dir/public.dump" | grep -v -E '^[0-9]+; [0-9]+ [0-9]+ SCHEMA - public ' | grep -v ' ACL ' > "$toc"
pg_restore --list "$dir/public.dump" | grep ' ACL ' | grep -v ' ACL - SCHEMA public ' > "$acl"
{
  echo "BEGIN;"
  if [[ $auth -eq 1 ]]; then pg_restore --data-only --file - "$dir/auth_users.dump"; fi
  pg_restore --no-owner --use-list "$toc" --file - "$dir/public.dump"
  cat <<'SQL'
SET search_path = public, pg_catalog;
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM anon, authenticated;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM anon, authenticated;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA public FROM PUBLIC, anon, authenticated;
SQL
  pg_restore --use-list "$acl" --file - "$dir/public.dump"
  echo "COMMIT;"
} | psql "$RESTORE_DATABASE_URL" -v ON_ERROR_STOP=1 -q -o /dev/null

# Verify: every table and count in the manifest must match the restored database.
fail=0
while IFS=$'\t' read -r table expected; do
  got="$(psql "$RESTORE_DATABASE_URL" -v ON_ERROR_STOP=1 -Atc "SELECT count(*) FROM $table")"
  if [[ "$got" != "$expected" ]]; then echo "MISMATCH $table: expected $expected, got $got" >&2; fail=1; fi
done < "$dir/manifest.tsv"
[[ $fail -eq 0 ]] || { echo "restore verification FAILED" >&2; exit 1; }
echo "restore verified: $(wc -l < "$dir/manifest.tsv") tables match the backup manifest"
