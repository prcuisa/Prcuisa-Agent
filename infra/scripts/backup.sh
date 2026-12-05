#!/usr/bin/env bash
# Logical backup of the application data: the `public` schema (schema, data, RLS policies, grants) plus the
# rows of auth.users that public.users references. Complements, does not replace, Supabase's own backups/PITR.
#
#   BACKUP_DATABASE_URL  session pooler (port 5432) or direct connection, NOT the transaction pooler (6543), e.g.
#                        postgresql://postgres.<ref>:...@aws-0-<region>.pooler.supabase.com:5432/postgres
#   BACKUP_DIR           where backups go (default ./backups), created with mode 700
#   BACKUP_KEEP_DAYS     prune backups older than this (default 14)
#   BACKUP_GPG_RECIPIENT optional: encrypt the backup to this GPG key and delete the plaintext
#
# Output: $BACKUP_DIR/prcuisa-<UTC stamp>/{public.dump, auth_users.dump, manifest.tsv, SHA256SUMS}
set -euo pipefail
umask 077
: "${BACKUP_DATABASE_URL:?set BACKUP_DATABASE_URL}"
OUT="${BACKUP_DIR:-./backups}"
KEEP_DAYS="${BACKUP_KEEP_DAYS:-14}"
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
dir="$OUT/prcuisa-$stamp"
mkdir -p "$dir"

pg_dump --format=custom --schema=public --no-owner --file "$dir/public.dump" "$BACKUP_DATABASE_URL"
pg_dump --format=custom --data-only --table=auth.users --file "$dir/auth_users.dump" "$BACKUP_DATABASE_URL"

# Row count per table, to verify a restore against.
psql "$BACKUP_DATABASE_URL" -v ON_ERROR_STOP=1 -AtF $'\t' -c "
  SELECT 'public.' || c.relname, (xpath('/row/n/text()', query_to_xml(format('SELECT count(*) AS n FROM public.%I', c.relname), false, true, '')))[1]::text
  FROM pg_class c WHERE c.relnamespace = 'public'::regnamespace AND c.relkind = 'r'
  UNION ALL SELECT 'auth.users', count(*)::text FROM auth.users
  ORDER BY 1" > "$dir/manifest.tsv"

(cd "$dir" && sha256sum public.dump auth_users.dump manifest.tsv > SHA256SUMS)

if [[ -n "${BACKUP_GPG_RECIPIENT:-}" ]]; then
  tar -C "$OUT" -cf - "prcuisa-$stamp" | gpg --batch --yes --encrypt --recipient "$BACKUP_GPG_RECIPIENT" \
    --output "$dir.tar.gpg"
  rm -rf "$dir"
  echo "backup written: $dir.tar.gpg"
else
  echo "backup written: $dir"
fi

find "$OUT" -maxdepth 1 -name 'prcuisa-*' -mtime +"$KEEP_DAYS" -exec rm -rf {} +
