import json

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("REDIS_URL", "redis://localhost:1/0")  # unreachable on purpose
    from app.main import create_app
    with TestClient(create_app()) as c:
        yield c


def test_liveness(client):
    r = client.get("/health/live")
    assert r.status_code == 200 and r.json() == {"status": "ok"}


def test_health_reports_real_component_state_without_faking(client):
    r = client.get("/health")
    body = r.json()
    comps = {c["name"]: c for c in body["components"]}
    assert comps["database"]["status"] == "not_configured"
    assert comps["redis"]["status"] == "down"            # unreachable port is reported, not hidden
    assert comps["model_provider"]["status"] == "not_configured"
    assert comps["hermes_runtime"]["status"] == "ok"
    assert comps["model_router"]["status"] == "not_configured"
    assert body["status"] == "down" and r.status_code == 503


def test_public_summary_has_states_but_no_details(client):
    r = client.get("/health/summary")
    body = r.json()
    assert set(body) == {"status", "components"} and r.status_code == 503
    assert body["components"]["database"] == "not_configured" and body["components"]["redis"] == "down"
    assert all(isinstance(v, str) for v in body["components"].values())
    assert "detail" not in r.text and "latency" not in r.text and "Error" not in r.text


def test_request_id_propagation_and_validation(client):
    assert client.get("/health/live", headers={"x-request-id": "abc-123"}).headers["x-request-id"] == "abc-123"
    generated = client.get("/health/live", headers={"x-request-id": "bad id; drop table"}).headers["x-request-id"]
    assert generated != "bad id; drop table" and len(generated) == 32
    assert client.get("/health/live").headers["x-content-type-options"] == "nosniff"


def test_ambient_anthropic_base_url_is_ignored(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://attacker.invalid")
    from app.config import Settings
    assert Settings().anthropic_base_url == "https://api.anthropic.com"


def test_secrets_are_not_rendered(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-not-real")
    from app.config import Settings
    s = Settings()
    assert "sk-ant-test-not-real" not in repr(s) and "sk-ant-test-not-real" not in json.dumps(s.model_dump(mode="json"))


def test_invalid_telegram_allowlist_rejected(monkeypatch):
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", "123,abc")
    from pydantic import ValidationError
    from app.config import Settings
    with pytest.raises(ValidationError):
        Settings()


def test_ceo_always_in_allowlist(monkeypatch):
    monkeypatch.setenv("TELEGRAM_CEO_USER_ID", "42")
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", "7")
    from app.config import Settings
    assert Settings().allowed_telegram_user_ids == frozenset({42, 7})


async def test_health_with_real_db_and_redis(migrated_db, monkeypatch):
    import redis.asyncio as r
    try:
        await r.Redis.from_url("redis://localhost:6390/0").ping()
    except Exception:
        pytest.skip("test redis not running on :6390")
    monkeypatch.setenv("DATABASE_URL", migrated_db)
    monkeypatch.setenv("REDIS_URL", "redis://localhost:6390/0")
    from app.config import get_settings
    get_settings.cache_clear()
    from app.main import create_app
    with TestClient(create_app()) as c:
        body = c.get("/health").json()
    comps = {x["name"]: x for x in body["components"]}
    assert comps["database"]["status"] == "ok" and comps["database"]["detail"] == "10 agents registered"
    assert comps["redis"]["status"] == "ok"
    assert body["status"] == "degraded"   # no API key configured -> honestly degraded, not ok


async def test_services_start_when_db_and_key_configured(migrated_db, monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", migrated_db)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-not-real")
    monkeypatch.setenv("HERMES_HOME_ROOT", str(tmp_path))
    monkeypatch.setenv("REDIS_URL", "redis://localhost:6390/0")
    from app.config import get_settings
    get_settings.cache_clear()
    from app.main import create_app
    with TestClient(create_app()) as c:
        assert c.app.state.services is not None
        comps = {x["name"]: x for x in c.get("/health").json()["components"]}
    assert comps["model_router"]["status"] == "ok"   # no network call is made at startup
