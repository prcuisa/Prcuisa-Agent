"""n8n client (signed webhooks, health) and the Phase 7 health components."""
import json
import time

import httpx
import pytest
from pydantic import SecretStr

from app.config import Settings
from app.core import health
from app.integrations.n8n import N8nClient, N8nError, client_from_settings, sign, verify

SECRET = "s" * 40


def transport(log, status=200, body=None):
    def handler(req: httpx.Request):
        log.append(req)
        if req.url.path == "/healthz":
            return httpx.Response(status, json=body if body is not None else {"status": "ok"})
        return httpx.Response(status, json={"accepted": True})
    return httpx.MockTransport(handler)


async def test_trigger_is_signed_and_verifiable():
    log = []
    c = N8nClient("https://n8n.example.test", SECRET, transport=transport(log))
    assert await c.trigger("prcuisa/daily-report", {"agent": "orbit", "n": 1}) == {"accepted": True}
    req = log[0]
    assert req.url == "https://n8n.example.test/webhook/prcuisa/daily-report"
    ts, sig = req.headers["x-prcuisa-timestamp"], req.headers["x-prcuisa-signature"]
    assert verify(SECRET, ts, req.content, sig)
    assert not verify(SECRET, ts, req.content + b" ", sig)                   # body tampered
    assert not verify("x" * 40, ts, req.content, sig)                         # wrong secret
    assert not verify(SECRET, str(int(time.time()) - 600), req.content, sign(SECRET, str(int(time.time()) - 600), req.content))
    assert json.loads(req.content) == {"agent": "orbit", "n": 1}
    await c.aclose()


@pytest.mark.parametrize("path", ["../admin", "/abs", "a b", "", "x" * 300])
async def test_trigger_rejects_bad_paths(path):
    c = N8nClient("https://n8n.example.test", SECRET, transport=transport([]))
    with pytest.raises(N8nError):
        await c.trigger(path, {})
    await c.aclose()


def test_configuration_is_validated():
    with pytest.raises(N8nError):
        N8nClient("http://n8n.example.test", SECRET)                           # https required by default
    with pytest.raises(N8nError):
        N8nClient("https://n8n.example.test", "short")
    assert client_from_settings(Settings(n8n_base_url=None)) is None
    internal = client_from_settings(Settings(n8n_base_url="http://n8n:5678", n8n_webhook_secret=SecretStr(SECRET),
                                             environment="production"))
    assert internal is not None                                               # Docker service name: allowed
    with pytest.raises(N8nError):
        client_from_settings(Settings(n8n_base_url="http://n8n.example.test", n8n_webhook_secret=SecretStr(SECRET),
                                      environment="production"))


async def test_health_ok_down_and_not_configured(monkeypatch):
    s = Settings(n8n_base_url="https://n8n.example.test", n8n_webhook_secret=SecretStr(SECRET), environment="production")
    assert (await health.check_n8n(s, transport=transport([]))).status == "ok"
    assert (await health.check_n8n(s, transport=transport([], status=503))).status == "down"
    assert (await health.check_n8n(s, transport=transport([], body={"status": "starting"}))).status == "down"
    assert (await health.check_n8n(Settings(n8n_base_url=None))).status == "not_configured"
    bad = Settings(n8n_base_url="http://n8n.example.test", n8n_webhook_secret=SecretStr(SECRET), environment="production")
    assert (await health.check_n8n(bad)).status == "down"


async def test_worker_component(monkeypatch):
    from redis.asyncio import Redis

    from app.orchestration.monitor import worker_started, worker_stopped
    r = Redis.from_url("redis://localhost:6390/0", decode_responses=True)
    try:
        await r.ping()
    except Exception as exc:
        pytest.skip(f"test Redis not reachable: {exc}")
    for k in await r.keys("prcuisa:worker:*"):
        await r.delete(k)
    monkeypatch.setattr(health, "get_redis", lambda: r)
    s = Settings()
    assert (await health.check_worker(s, expected=False)).status == "not_configured"
    assert (await health.check_worker(s, expected=True)).status == "down"
    await worker_started(r, "health-test")
    ok = await health.check_worker(s, expected=True)
    assert ok.status == "ok" and "1 worker" in ok.detail
    await worker_stopped(r, "health-test")
    assert (await health.check_worker(s, expected=True)).status == "down"
    await r.delete("prcuisa:worker:health-test")
    await r.aclose()
