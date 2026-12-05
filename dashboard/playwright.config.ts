import { defineConfig, devices } from "@playwright/test";

// End-to-end smoke tests: real Next.js production build + real FastAPI backend + local Postgres/Redis,
// with a fake Supabase Auth server issuing HS256 tokens. Run via `npm run e2e` (see e2e/run.sh).
const SECRET = process.env.E2E_JWT_SECRET ?? "e2e-only-jwt-secret-0123456789abcdef0123";
const DB = process.env.E2E_DATABASE_URL ?? "postgresql://postgres@localhost:54329/prcuisa_e2e?host=/tmp";
const BACKEND = process.env.E2E_BACKEND_DIR ?? "../backend";

export default defineConfig({
  testDir: "./e2e",
  timeout: 45_000,
  expect: { timeout: 10_000 },
  fullyParallel: false,
  workers: 1,
  retries: 0,
  reporter: [["list"]],
  use: { baseURL: "http://127.0.0.1:3100", trace: "off", ...devices["Desktop Chrome"] },
  webServer: [
    {
      command: "node e2e/fake-gotrue.mjs",
      url: "http://127.0.0.1:54400/auth/v1/health",
      env: { SUPABASE_JWT_SECRET: SECRET, FAKE_GOTRUE_PORT: "54400" },
      reuseExistingServer: false,
    },
    {
      command: `cd ${BACKEND} && uv run uvicorn app.main:app --host 127.0.0.1 --port 8100`,
      url: "http://127.0.0.1:8100/health",
      env: {
        DATABASE_URL: DB, SUPABASE_JWT_SECRET: SECRET, REDIS_URL: "redis://localhost:6390/5",
        HERMES_HOME_ROOT: "/tmp/prcuisa-e2e-hermes", WORKER_EMBEDDED: "false", ENVIRONMENT: "test",
      },
      timeout: 60_000,
      reuseExistingServer: false,
    },
    {
      // The same standalone server the container runs (see Dockerfile); e2e/run.sh copies the static assets.
      command: "node .next/standalone/server.js",
      url: "http://127.0.0.1:3100/login",
      env: { API_INTERNAL_URL: "http://127.0.0.1:8100", HOSTNAME: "127.0.0.1", PORT: "3100" },
      timeout: 60_000,
      reuseExistingServer: false,
    },
  ],
});
