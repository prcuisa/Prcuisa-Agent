"""Multi-provider model layer (ADR-018): the OpenAI-compatible provider against a mock HTTP transport, model-spec
parsing, provider configuration, cross-provider routing and fallbacks, free-model pricing, Hermes eligibility,
health and preflight. No network: every key below is a generated test string, not a real credential."""
import json
import secrets
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from app.config import Settings
from app.models.budget import BudgetGuard
from app.models.circuit import CircuitBreaker
from app.models.pricing import PriceBook
from app.models.providers.base import (
    ProviderAuthError, ProviderRateLimited, ProviderRequestError, ProviderUnavailable,
)
from app.models.providers.openai_compat import OpenAICompatibleProvider
from app.models.providers.registry import (
    PRESETS, ProviderRegistry, api_key, build_registry, provider_specs, split_spec,
)
from app.models.providers.scripted import ScriptedProvider
from app.models.router import ModelCallFailed, ModelRouter, RouterConfig
from app.models.types import CallContext, Message, ModelRequest, ProviderResponse, Usage
from app.repositories.memory import InMemoryAuditSink, InMemoryUsageStore

KEY = "test-" + secrets.token_hex(16)
MSGS = (Message("user", "hi"),)


def ok_body(content="hello", model="m-served", usage=None, finish="stop", **msg):
    return {"id": "x", "model": model, "choices": [{"index": 0, "finish_reason": finish,
                                                    "message": {"role": "assistant", "content": content, **msg}}],
            "usage": usage if usage is not None else {"prompt_tokens": 120, "completion_tokens": 30,
                                                       "prompt_tokens_details": {"cached_tokens": 20}}}


def provider(handler, **kw):
    seen = []

    def wrap(request: httpx.Request):
        seen.append(request)
        return handler(request)
    kw.setdefault("api_key", KEY)
    p = OpenAICompatibleProvider(name=kw.pop("name", "groq"), base_url=kw.pop("base_url", "https://api.example.test/v1/"),
                                 client=httpx.AsyncClient(transport=httpx.MockTransport(wrap)), **kw)
    return p, seen


# ------------------------------------------------------------------ OpenAI-compatible provider
async def test_request_shape_and_response_mapping():
    p, seen = provider(lambda r: httpx.Response(200, json=ok_body("<think>hmm</think>\nhello")),
                       max_tokens_param="max_completion_tokens", reasoning_effort=True)
    r = await p.complete(model_id="gpt-x", system="SYS", messages=MSGS, max_tokens=99, effort="xhigh")
    req = seen[0]
    assert str(req.url) == "https://api.example.test/v1/chat/completions"
    assert req.headers["authorization"] == f"Bearer {KEY}"
    body = json.loads(req.content)
    assert body["messages"][0] == {"role": "system", "content": "SYS"} and body["messages"][1]["content"] == "hi"
    assert body["max_completion_tokens"] == 99 and "max_tokens" not in body
    assert body["reasoning_effort"] == "high" and "response_format" not in body
    assert r.text == "hello"                                  # leading reasoning block stripped
    assert r.usage == Usage(input_tokens=100, output_tokens=30, cache_read_tokens=20)
    assert r.model_id == "m-served" and r.stop_reason == "end_turn"


@pytest.mark.parametrize("mode", ["json_schema", "json_object", "none"])
async def test_structured_output_modes(mode):
    p, seen = provider(lambda r: httpx.Response(200, json=ok_body('{"a":1}')), json_mode=mode)
    schema = {"type": "object", "properties": {"a": {"type": "integer"}}}
    await p.complete(model_id="m", system="SYS", messages=MSGS, max_tokens=10, effort="low", json_schema=schema)
    body = json.loads(seen[0].content)
    assert "reasoning_effort" not in body and body["max_tokens"] == 10   # effort only where enabled
    if mode == "json_schema":
        assert body["response_format"]["json_schema"]["schema"] == schema
        assert body["messages"][0]["content"] == "SYS"
    else:
        assert body.get("response_format") == ({"type": "json_object"} if mode == "json_object" else None)
        assert '"integer"' in body["messages"][0]["content"]     # schema given in the prompt instead


@pytest.mark.parametrize("status, headers, exc, retry_after", [
    (429, {"retry-after": "7"}, ProviderRateLimited, 7.0),
    (401, {}, ProviderAuthError, None),
    (403, {}, ProviderAuthError, None),
    (400, {}, ProviderRequestError, None),
    (404, {}, ProviderRequestError, None),
    (500, {}, ProviderUnavailable, None),
    (503, {}, ProviderUnavailable, None),
    (408, {}, ProviderUnavailable, None),
])
async def test_http_errors_map_to_provider_errors(status, headers, exc, retry_after):
    p, _ = provider(lambda r: httpx.Response(status, headers=headers, json={"error": {"message": "nope"}}))
    with pytest.raises(exc) as ei:
        await p.complete(model_id="m", system="s", messages=MSGS, max_tokens=5, effort=None)
    assert "nope" in str(ei.value) and KEY not in str(ei.value)
    if retry_after is not None:
        assert ei.value.retry_after == retry_after


async def test_error_in_200_body_timeouts_and_connection_errors():
    p, _ = provider(lambda r: httpx.Response(200, json={"error": {"code": 502, "message": "upstream down"}}))
    with pytest.raises(ProviderUnavailable, match="upstream down"):
        await p.complete(model_id="m", system="s", messages=MSGS, max_tokens=5, effort=None)
    p, _ = provider(lambda r: httpx.Response(200, json={"error": {"code": 400, "message": "bad model"}}))
    with pytest.raises(ProviderRequestError):
        await p.complete(model_id="m", system="s", messages=MSGS, max_tokens=5, effort=None)

    def boom(exc):
        def h(r):
            raise exc
        return h
    for e in (httpx.ReadTimeout("t"), httpx.ConnectError("c")):
        p, _ = provider(boom(e))
        with pytest.raises(ProviderUnavailable) as ei:
            await p.complete(model_id="m", system="s", messages=MSGS, max_tokens=5, effort=None)
        assert ei.value.retryable


async def test_refusal_length_and_missing_usage():
    p, _ = provider(lambda r: httpx.Response(200, json=ok_body(None, refusal="I can't help with that")))
    r = await p.complete(model_id="m", system="s", messages=MSGS, max_tokens=5, effort=None)
    assert r.stop_reason == "refusal" and r.refusal_category == "refusal"
    p, _ = provider(lambda r: httpx.Response(200, json=ok_body("x", finish="content_filter")))
    r = await p.complete(model_id="m", system="s", messages=MSGS, max_tokens=5, effort=None)
    assert r.stop_reason == "refusal" and r.refusal_category == "content_filter"
    p, _ = provider(lambda r: httpx.Response(200, json=ok_body("partial", finish="length", usage={})))
    r = await p.complete(model_id="m", system="s" * 700, messages=MSGS, max_tokens=5, effort=None)
    assert r.stop_reason == "max_tokens"
    assert r.usage.input_tokens > 200 and r.usage.output_tokens > 0     # estimated, never recorded as free


def test_key_required_unless_local():
    with pytest.raises(ProviderAuthError, match="groq"):
        OpenAICompatibleProvider(name="groq", base_url="https://x.test/v1", api_key=None)
    p = OpenAICompatibleProvider(name="ollama", base_url="http://ollama:11434/v1", api_key=None, require_key=False)
    assert "Authorization" not in p._headers


# ------------------------------------------------------------------ specs and configuration
@pytest.mark.parametrize("spec, expect", [
    ("claude-sonnet-5-5", ("anthropic", "claude-sonnet-5-5")),
    ("groq:llama-3.3-70b-versatile", ("groq", "llama-3.3-70b-versatile")),
    ("openrouter:meta-llama/llama-3.3-70b-instruct:free", ("openrouter", "meta-llama/llama-3.3-70b-instruct:free")),
    ("ollama:qwen3:8b", ("ollama", "qwen3:8b")),
    ("qwen3:8b", ("anthropic", "qwen3:8b")),                 # unknown prefix: a bare id of the default provider
    ("anthropic:claude-opus-5-5", ("anthropic", "claude-opus-5-5")),
])
def test_split_spec(spec, expect):
    assert split_spec(spec, PRESETS, "anthropic") == expect


def settings(**kw) -> Settings:
    return Settings(_env_file=None, **kw)


def test_provider_json_overrides_and_custom_providers(monkeypatch):
    s = settings(model_providers_json=json.dumps({
        "groq": {"json_mode": "json_schema"},
        "vllm": {"base_url": "http://vllm:8000/v1", "free": True},
        "acme": {"base_url": "https://llm.acme.test/v1", "api_key_env": "ACME_API_KEY"},
    }), ollama_base_url="http://ollama:11434/v1")
    specs = provider_specs(s)
    assert specs["groq"].json_mode == "json_schema" and specs["groq"].base_url == PRESETS["groq"].base_url
    assert specs["vllm"].free and specs["vllm"].key_env is None and specs["vllm"].local
    assert specs["ollama"].base_url == "http://ollama:11434/v1" and specs["ollama"].local
    assert not specs["acme"].local
    monkeypatch.setenv("ACME_API_KEY", KEY)
    assert api_key(specs["acme"], s) == KEY


@pytest.mark.parametrize("cfg, msg", [
    ({"acme": {"base_url": "https://x.test", "api_key_env": "DATABASE_URL"}}, "NAME_API_KEY"),
    ({"acme": {"api_key_env": "ACME_API_KEY"}}, "needs base_url"),
    ({"groq": {"temperature": 1}}, "unknown fields"),
    ({"anthropic": {"base_url": "https://x.test"}}, "cannot redefine anthropic"),
    ({"Bad Name": {"base_url": "https://x.test"}}, "invalid provider"),
    ({"acme": {"base_url": "https://x.test", "json_mode": "xml"}}, "json_mode"),
])
def test_provider_json_is_validated(cfg, msg):
    with pytest.raises(ValueError, match=msg):
        provider_specs(settings(model_providers_json=json.dumps(cfg)))


def test_registry_rejects_unknown_default_and_builds_lazily():
    with pytest.raises(ValueError, match="DEFAULT_MODEL_PROVIDER"):
        build_registry(settings(default_model_provider="nope"))
    reg = build_registry(settings(groq_api_key=KEY))
    assert isinstance(reg.get("groq"), OpenAICompatibleProvider) and reg.get("groq") is reg.get("groq")
    assert isinstance(reg.get("ollama"), OpenAICompatibleProvider)          # local: no key needed
    with pytest.raises(ProviderAuthError, match="openai"):
        reg.get("openai")
    assert reg.is_free("ollama:llama3.2") and reg.is_free("openrouter:x/y:free")
    assert not reg.is_free("openrouter:x/y") and not reg.is_free("groq:llama")


# ------------------------------------------------------------------ routing across providers
ORG = uuid4()
CTX = CallContext(organization_id=ORG, agent_id=uuid4())


def reply(name, text="ok"):
    return ScriptedProvider(lambda m, s, x: ProviderResponse(f"{name}:{text}", Usage(1000, 100), m, "end_turn"), name=name)


def multi_router(providers: dict, tiers: dict, fallbacks=(), pricing=None, max_attempts=2):
    def factory(spec):
        raise ProviderAuthError(f"API key for model provider {spec.name!r} is not configured")
    reg = ProviderRegistry(dict(PRESETS), "anthropic", factory, providers)
    usage = InMemoryUsageStore()

    async def sleep(_):
        return None
    router = ModelRouter(
        provider=reg, config=RouterConfig(tiers, {"strong": "high", "default": "medium", "lightweight": "low"},
                                          max_attempts_per_model=max_attempts, fallbacks=tuple(fallbacks)),
        prices=PriceBook.from_settings(json.dumps(pricing) if pricing else None), usage=usage,
        budget=BudgetGuard(usage, org_daily_usd=Decimal(20), org_monthly_usd=Decimal(400), tz="Asia/Jakarta"),
        audit=InMemoryAuditSink(), breaker=CircuitBreaker(), sleep=sleep)
    return router, usage


TIERS = {"strong": "claude-opus-5-5", "default": "groq:llama-3.3-70b-versatile", "lightweight": "ollama:qwen3:8b"}
PRICING = {"groq:llama-3.3-70b-versatile": {"input": 0.59, "output": 0.79}}


def req(tier, **kw):
    return ModelRequest(tier=tier, system="s", messages=MSGS, **kw)


async def test_each_tier_goes_to_its_provider_with_usage_and_cost():
    ps = {"anthropic": reply("anthropic"), "groq": reply("groq"), "ollama": reply("ollama")}
    router, usage = multi_router(ps, TIERS, pricing=PRICING)
    r1 = await router.complete(CTX, req("default"))
    r2 = await router.complete(CTX, req("lightweight"))
    r3 = await router.complete(CTX, req("strong"))
    assert (r1.text, r2.text, r3.text) == ("groq:ok", "ollama:ok", "anthropic:ok")
    assert ps["groq"].calls[0]["model_id"] == "llama-3.3-70b-versatile"     # prefix stripped
    assert ps["ollama"].calls[0]["model_id"] == "qwen3:8b"
    recs = [rec for _, rec in usage.records]
    assert [(x.provider, x.model_id) for x in recs] == [
        ("groq", "llama-3.3-70b-versatile"), ("ollama", "qwen3:8b"), ("anthropic", "claude-opus-5-5")]
    assert r1.cost_usd == Decimal("0.000669")       # 1000 x 0.59 + 100 x 0.79 per million
    assert r2.cost_usd == Decimal(0)                # local inference is free
    assert r3.cost_usd == Decimal("0.006000")


def test_paid_model_without_price_fails_fast_free_model_does_not():
    with pytest.raises(KeyError, match="groq:llama-3.3-70b-versatile"):
        multi_router({}, TIERS)
    multi_router({}, {**TIERS, "default": "openrouter:meta-llama/llama-3.3-70b-instruct:free"})


async def test_fallback_to_another_provider_after_retryable_failures():
    down = ScriptedProvider(lambda m, s, x: ProviderUnavailable("overloaded", status=503), name="groq")
    ps = {"groq": down, "ollama": reply("ollama")}
    tiers = {"strong": "groq:llama-3.3-70b-versatile", "default": "groq:llama-3.3-70b-versatile",
             "lightweight": "groq:llama-3.3-70b-versatile"}
    router, usage = multi_router(ps, tiers, fallbacks=["ollama:qwen3:8b"], pricing=PRICING)
    r = await router.complete(CTX, req("default"))
    assert r.text == "ollama:ok" and r.fallback_from == "groq:llama-3.3-70b-versatile"
    assert [(x.provider, x.success) for _, x in usage.records] == [("groq", False), ("groq", False), ("ollama", True)]
    with pytest.raises(ModelCallFailed):                    # fallbacks are opt-out per request
        await router.complete(CTX, req("default", allow_tier_fallback=False))


async def test_auth_failure_moves_to_another_provider_but_bad_request_does_not():
    ps = {"anthropic": reply("anthropic")}             # groq has no key: the factory raises ProviderAuthError
    tiers = {**TIERS, "lightweight": "claude-haiku-5-5"}
    router, usage = multi_router(ps, tiers, pricing=PRICING)
    r = await router.complete(CTX, req("default"))
    assert r.text == "anthropic:ok" and r.model_id == "claude-haiku-5-5"
    assert "ProviderAuthError" in usage.records[0][1].error and usage.records[0][1].provider == "groq"

    bad = ScriptedProvider(lambda m, s, x: ProviderRequestError("invalid schema", status=400), name="groq")
    router, _ = multi_router({"groq": bad, "anthropic": reply("anthropic")}, tiers, pricing=PRICING)
    with pytest.raises(ModelCallFailed, match="invalid schema"):
        await router.complete(CTX, req("default"))


async def test_agent_override_can_name_any_provider():
    ps = {"anthropic": reply("anthropic"), "groq": reply("groq"), "ollama": reply("ollama")}
    router, _ = multi_router(ps, TIERS, pricing=PRICING)
    r = await router.complete(CTX, req("strong", model_id_override="ollama:llama3.2"))
    assert r.text == "ollama:ok" and ps["ollama"].calls[0]["model_id"] == "llama3.2" and r.cost_usd == 0


# ------------------------------------------------------------------ Hermes stays on Anthropic
def test_hermes_serves_only_anthropic_models(tmp_path):
    from app.runtime.hermes import HermesRuntimeAdapter
    reg = ProviderRegistry(dict(PRESETS), "anthropic", None)
    h = HermesRuntimeAdapter(api_key=None, base_url="https://api.anthropic.com", home_root=tmp_path,
                             tier_models={"strong": "claude-opus-5-5"}, resolve=reg.resolve,
                             prices=PriceBook.from_settings(None), usage=None, budget=None)
    agent = lambda tier, override=None: SimpleNamespace(tier=tier, model_id_override=override)  # noqa: E731
    assert h.model_for(agent("strong")) == "claude-opus-5-5"
    assert h.model_for(agent("strong", "anthropic:claude-sonnet-5-5")) == "claude-sonnet-5-5"
    assert not h.can_serve(agent("default"))                       # default tier is on another provider
    assert not h.can_serve(agent("strong", "groq:llama-3.3-70b-versatile"))


def test_container_fails_fast_without_the_key_of_a_tier_provider(monkeypatch):
    from app.agents.definitions import load_definitions
    from app.config import REPO_ROOT
    from app.core.container import build_services
    defs = load_definitions(REPO_ROOT / "agents")
    s = settings(default_model_id="groq:llama-3.3-70b-versatile", model_pricing_json=json.dumps(PRICING),
                 anthropic_api_key="sk-ant-api03-" + secrets.token_hex(20))
    with pytest.raises(ProviderAuthError, match="groq"):
        build_services(s, None, defs)
    s = settings(default_model_provider="groq", default_model_id="llama-3.3-70b-versatile",
                 strong_model_id="llama-3.3-70b-versatile", lightweight_model_id="ollama:qwen3:8b",
                 model_pricing_json=json.dumps({"llama-3.3-70b-versatile": {"input": 0.59, "output": 0.79}}),
                 groq_api_key=KEY)
    svc = build_services(s, None, defs)
    assert svc.hermes is None                                      # no Anthropic tier: Hermes is off
    assert svc.router.registry.names_in_use(svc.router.model_specs) == ["groq", "ollama"]


# ------------------------------------------------------------------ health
def test_health_reports_providers_in_use_without_values():
    from app.core.health import check_model_provider
    h = check_model_provider(settings(default_model_id="groq:llama-3.3-70b-versatile",
                                      lightweight_model_id="ollama:qwen3:8b", strong_model_id="groq:x"))
    assert h.status == "not_configured" and "groq" in h.detail and "ollama" not in h.detail.split("(")[0]
    h = check_model_provider(settings(default_model_id="groq:llama-3.3-70b-versatile", groq_api_key=KEY,
                                      lightweight_model_id="ollama:qwen3:8b", strong_model_id="groq:x"))
    assert h.status == "ok" and "groq, ollama" in h.detail and KEY not in h.detail
