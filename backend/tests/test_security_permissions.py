"""Phase 6 permission matrix: every HTTP route of the app is enumerated, so a new endpoint that forgets its
auth dependency fails here. Expected per caller:

  no token / bad token -> 401 (dashboard API) ; non-member -> 403 ; viewer: reads OK, writes 403 ;
  owner without MFA: writes 403 ; owner with MFA: allowed (or a domain error, never 401/403).
"""
import re
import uuid

import pytest

from tests.test_dashboard_api import CEO, OUTSIDER, VIEWER, api, h, token  # noqa: F401  (api is a fixture)

PUBLIC = {("GET", "/health"), ("GET", "/health/live"), ("GET", "/health/summary"), ("POST", "/telegram/webhook/{slug}")}
BODIES = {
    ("POST", "/api/v1/tasks"): {"request": "Do something useful"},
    ("POST", "/api/v1/approvals/{approval_id}/decide"): {"decision": "reject"},
    ("PATCH", "/api/v1/agents/{slug}"): {"status": "idle"},
    ("PATCH", "/api/v1/schedules/{schedule_id}"): {"enabled": False},
}


def _routes(app):
    out = []
    for r in app.routes:
        for m in getattr(r, "methods", set()) - {"HEAD", "OPTIONS"}:
            out.append((m, r.path))
    return sorted(out)


def _fill(path):
    def sub(m):
        name = m.group(1)
        return "nova" if name == "slug" else str(uuid.uuid4())
    return re.sub(r"\{([a-z_]+)\}", sub, path)


def _call(c, method, path, headers):
    kw = {"headers": headers}
    if (method, path) in BODIES:
        kw["json"] = BODIES[(method, path)]
    if path.endswith("/events"):
        return None   # streaming endpoint: covered separately below
    return c.request(method, _fill(path), **kw)


async def test_every_route_is_public_by_design_or_authenticated(api):
    c = api["c"]
    routes = [r for r in _routes(c.app) if not r[1].startswith(("/docs", "/openapi", "/redoc"))]
    unknown = [r for r in routes if r not in PUBLIC and not r[1].startswith("/api/v1/")]
    assert unknown == [], "new route outside /api/v1 must be added to PUBLIC deliberately or moved"
    for method, path in routes:
        if (method, path) in PUBLIC:
            continue
        for headers in ({}, {"Authorization": "Bearer not-a-jwt"}, h(token(CEO, secret="wrong-" + "z" * 40))):
            r = _call(c, method, path, headers)
            if r is not None:
                assert r.status_code == 401, (method, path, headers, r.status_code)
        r = _call(c, method, path, h(token(OUTSIDER)))
        if r is not None:
            assert r.status_code == 403, (method, path, "non-member", r.status_code)
    # the event stream too
    assert c.get("/api/v1/events").status_code == 401
    assert c.get("/api/v1/events", headers=h(token(OUTSIDER))).status_code == 403


async def test_writes_need_owner_or_admin_with_mfa(api):
    c = api["c"]
    writes = [(m, p) for m, p in _routes(c.app) if p.startswith("/api/v1/") and m in ("POST", "PATCH", "PUT", "DELETE")]
    assert len(writes) >= 5
    for method, path in writes:
        for who, tok in (("viewer", token(VIEWER)), ("owner aal1", token(CEO, aal="aal1"))):
            r = _call(c, method, path, h(tok))
            assert r.status_code == 403, (method, path, who, r.status_code)
        r = _call(c, method, path, h(token(CEO)))
        assert r.status_code not in (401, 403), (method, path, "owner aal2", r.status_code, r.text)
    # nothing was changed by the refused calls
    assert await api["pool"].fetchval("SELECT count(*) FROM audit_logs WHERE actor_type='user' AND result='success' "
                                      "AND action <> 'agent.update'") == 0


async def test_reads_are_open_to_viewers_except_the_audit_log(api):
    c = api["c"]
    reads = [p for m, p in _routes(c.app) if m == "GET" and p.startswith("/api/v1/") and "{" not in p and p != "/api/v1/events"]
    for path in reads:
        r = c.get(path, headers=h(token(VIEWER)))
        assert r.status_code == (403 if path == "/api/v1/audit" else 200), (path, r.status_code)


@pytest.mark.parametrize("mfa_required", ["false"])
async def test_mfa_requirement_can_be_relaxed_only_by_configuration(api, monkeypatch, mfa_required):
    # with the default (true) an aal1 owner is refused; this is checked above. Here: explicit opt-out.
    from app.config import get_settings
    monkeypatch.setenv("REQUIRE_MFA_FOR_WRITES", mfa_required)
    get_settings.cache_clear()
    try:
        r = api["c"].patch("/api/v1/agents/nova", json={"status": "idle"}, headers=h(token(CEO, aal="aal1")))
        assert r.status_code == 200
        assert api["c"].patch("/api/v1/agents/nova", json={"status": "idle"}, headers=h(token(VIEWER))).status_code == 403
    finally:
        get_settings.cache_clear()


async def test_writes_are_rate_limited_per_user(api, monkeypatch):
    from app.config import get_settings
    from redis.asyncio import Redis
    r = Redis.from_url("redis://localhost:6390/0")
    for k in await r.keys("api:rl:*"):
        await r.delete(k)
    await r.aclose()
    monkeypatch.setenv("API_WRITE_RATE_PER_MINUTE", "1")
    monkeypatch.setenv("API_WRITE_BURST", "3")
    get_settings.cache_clear()
    c = api["c"]
    for attr in ("_api_limiter_write", "_api_limiter_read"):
        if hasattr(c.app.state, attr):
            delattr(c.app.state, attr)
    codes = [c.patch("/api/v1/agents/nova", json={"status": "idle"}, headers=h(token(CEO))).status_code for _ in range(5)]
    assert codes == [200, 200, 200, 429, 429]
    limited = c.patch("/api/v1/agents/nova", json={"status": "idle"}, headers=h(token(CEO)))
    assert int(limited.headers["retry-after"]) >= 1
    # reads use a separate, larger bucket and are unaffected
    assert c.get("/api/v1/me", headers=h(token(CEO))).status_code == 200
    get_settings.cache_clear()
