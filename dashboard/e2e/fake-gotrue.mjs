// Minimal stand-in for Supabase Auth (GoTrue) for end-to-end tests: password sign-in, refresh, user and
// logout, issuing HS256 JWTs the backend verifies with SUPABASE_JWT_SECRET. Test use only, loopback only.
import { createHmac, randomBytes } from "node:crypto";
import { readFileSync } from "node:fs";
import { createServer } from "node:http";

const PORT = Number(process.env.FAKE_GOTRUE_PORT ?? 54400);
const SECRET = process.env.SUPABASE_JWT_SECRET;
const TTL = Number(process.env.FAKE_GOTRUE_TTL ?? 3600);
if (!SECRET || SECRET.length < 32) throw new Error("SUPABASE_JWT_SECRET (>=32 chars) is required");
const { password, users } = JSON.parse(readFileSync(new URL("./users.json", import.meta.url), "utf8"));
const refreshTokens = new Map(); // token -> user id

const b64 = (v) => Buffer.from(typeof v === "string" ? v : JSON.stringify(v)).toString("base64url");
function sign(payload) {
  const head = b64({ alg: "HS256", typ: "JWT" });
  const body = b64(payload);
  return `${head}.${body}.${createHmac("sha256", SECRET).update(`${head}.${body}`).digest("base64url")}`;
}
function verify(token) {
  const [h, p, s] = String(token).split(".");
  if (!h || !p || !s) return null;
  if (createHmac("sha256", SECRET).update(`${h}.${p}`).digest("base64url") !== s) return null;
  const claims = JSON.parse(Buffer.from(p, "base64url").toString());
  return claims.exp > Date.now() / 1000 ? claims : null;
}
const userObject = (u) => ({
  id: u.id, aud: "authenticated", role: "authenticated", email: u.email, email_confirmed_at: "2026-01-01T00:00:00Z",
  app_metadata: { provider: "email", providers: ["email"] }, user_metadata: {}, identities: [],
  factors: u.aal === "aal2" ? [{ id: `f-${u.id}`, factor_type: "totp", status: "verified", created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z" }] : [],
  created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z",
});
function session(u) {
  const now = Math.floor(Date.now() / 1000);
  const amr = [{ method: "password", timestamp: now }, ...(u.aal === "aal2" ? [{ method: "totp", timestamp: now }] : [])];
  const access_token = sign({ sub: u.id, aud: "authenticated", role: "authenticated", email: u.email, aal: u.aal, amr,
    session_id: randomBytes(8).toString("hex"), iat: now, exp: now + TTL, iss: `http://127.0.0.1:${PORT}/auth/v1` });
  const refresh_token = randomBytes(16).toString("hex");
  refreshTokens.set(refresh_token, u.id);
  return { access_token, token_type: "bearer", expires_in: TTL, expires_at: now + TTL, refresh_token, user: userObject(u) };
}

const CORS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Headers": "authorization, apikey, content-type, x-client-info, x-supabase-api-version",
  "Access-Control-Allow-Methods": "GET, POST, PUT, OPTIONS",
};
function send(res, status, body) {
  res.writeHead(status, { "Content-Type": "application/json", ...CORS });
  res.end(body === undefined ? "" : JSON.stringify(body));
}
const fail = (res, status, code, msg) => send(res, status, { code: status, error_code: code, msg, error: code, error_description: msg });

createServer(async (req, res) => {
  const url = new URL(req.url, "http://x");
  if (req.method === "OPTIONS") return send(res, 204);
  let body = {};
  if (req.method === "POST") {
    const chunks = [];
    for await (const c of req) chunks.push(c);
    try { body = JSON.parse(Buffer.concat(chunks).toString() || "{}"); } catch { return fail(res, 400, "bad_json", "invalid JSON"); }
  }
  const bearer = (req.headers.authorization ?? "").replace(/^Bearer /i, "");
  if (url.pathname === "/auth/v1/token" && req.method === "POST") {
    const grant = url.searchParams.get("grant_type");
    if (grant === "password") {
      const u = users.find((x) => x.email === body.email);
      if (!u || body.password !== password) return fail(res, 400, "invalid_credentials", "Invalid login credentials");
      return send(res, 200, session(u));
    }
    if (grant === "refresh_token") {
      const id = refreshTokens.get(body.refresh_token);
      const u = users.find((x) => x.id === id);
      if (!u) return fail(res, 400, "refresh_token_not_found", "Invalid Refresh Token");
      refreshTokens.delete(body.refresh_token);
      return send(res, 200, session(u));
    }
    return fail(res, 400, "unsupported_grant_type", "unsupported grant");
  }
  if (url.pathname === "/auth/v1/user" && req.method === "GET") {
    const claims = verify(bearer);
    const u = claims && users.find((x) => x.id === claims.sub);
    return u ? send(res, 200, userObject(u)) : fail(res, 401, "bad_jwt", "invalid JWT");
  }
  if (url.pathname === "/auth/v1/logout") return send(res, 204);
  if (url.pathname === "/auth/v1/.well-known/jwks.json") return send(res, 200, { keys: [] });
  if (url.pathname === "/auth/v1/health") return send(res, 200, { name: "fake-gotrue" });
  return fail(res, 404, "not_found", "not found");
}).listen(PORT, "127.0.0.1", () => console.log(`fake GoTrue on http://127.0.0.1:${PORT}`));
