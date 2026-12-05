#!/usr/bin/env bash
# Seeds a throw-away local database, builds the dashboard against the fake Auth server, runs Playwright.
# Requires local Postgres (TEST_DATABASE_ADMIN_URL) and Redis on :6390. Never point this at real services.
set -euo pipefail
cd "$(dirname "$0")/.."
ADMIN="${TEST_DATABASE_ADMIN_URL:-postgresql://postgres@localhost:54329/postgres?host=/tmp}"
(cd ../backend && uv run python tests/e2e_seed.py "$ADMIN" prcuisa_e2e)
export E2E_DATABASE_URL="${ADMIN/\/postgres\?//prcuisa_e2e?}"
# Public values baked into the client bundle: loopback Auth URL and a dummy publishable key.
NEXT_PUBLIC_SUPABASE_URL=http://127.0.0.1:54400 NEXT_PUBLIC_SUPABASE_ANON_KEY=e2e-dummy-publishable-key-0000000000 \
  NEXT_TELEMETRY_DISABLED=1 npx next build >/dev/null
rm -rf .next/standalone/.next/static .next/standalone/public
cp -r .next/static .next/standalone/.next/static && cp -r public .next/standalone/public
NEXT_PUBLIC_SUPABASE_URL=http://127.0.0.1:54400 NEXT_PUBLIC_SUPABASE_ANON_KEY=e2e-dummy-publishable-key-0000000000 \
  npx playwright test --trace off "$@"
