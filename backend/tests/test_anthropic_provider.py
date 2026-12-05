"""AnthropicProvider against a mocked HTTP transport: verifies the exact wire request and error mapping."""
import json

import anthropic
import httpx
import pytest

from app.models.providers.anthropic import FALLBACK_BETA, AnthropicProvider
from app.models.providers.base import ProviderAuthError, ProviderRateLimited, ProviderRequestError, ProviderUnavailable
from app.models.types import Message

OK_BODY = {
    "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
    "content": [{"type": "thinking", "thinking": "", "signature": "x"}, {"type": "text", "text": "Hello CEO"}],
    "stop_reason": "end_turn", "stop_sequence": None,
    "usage": {"input_tokens": 12, "output_tokens": 5, "cache_read_input_tokens": 3, "cache_creation_input_tokens": 0},
}


def provider(handler, fallbacks="default", seen=None):
    def h(request: httpx.Request):
        if seen is not None:
            seen.append(request)
        return handler(request)
    client = anthropic.AsyncAnthropic(api_key="sk-test", base_url="https://api.anthropic.com", max_retries=0,
                                      http_client=httpx.AsyncClient(transport=httpx.MockTransport(h)))
    return AnthropicProvider(api_key="sk-test", base_url="https://api.anthropic.com", client=client,
                             server_fallbacks=fallbacks)


async def call(p):
    return await p.complete(model_id="claude-opus-5-5", system="sys", messages=(Message("user", "hi"),),
                            max_tokens=100, effort="high")


async def test_request_shape_and_usage_mapping():
    seen = []
    r = await call(provider(lambda req: httpx.Response(200, json=OK_BODY), seen=seen))
    body = json.loads(seen[0].content)
    assert seen[0].url.host == "api.anthropic.com" and seen[0].url.path == "/v1/messages"
    assert FALLBACK_BETA in seen[0].headers["anthropic-beta"]
    assert body["fallbacks"] == "default" and body["output_config"] == {"effort": "high"}
    assert body["model"] == "claude-opus-5-5" and body["system"] == "sys" and "thinking" not in body
    assert seen[0].headers["x-api-key"] == "sk-test"
    assert r.text == "Hello CEO" and r.usage.input_tokens == 12 and r.usage.cache_read_tokens == 3


async def test_fallbacks_off_uses_plain_endpoint():
    seen = []
    await call(provider(lambda req: httpx.Response(200, json=OK_BODY), fallbacks="off", seen=seen))
    assert "anthropic-beta" not in seen[0].headers and "fallbacks" not in json.loads(seen[0].content)


async def test_refusal_category_extracted():
    body = dict(OK_BODY, content=[], stop_reason="refusal",
                stop_details={"type": "refusal", "category": "cyber", "explanation": "x"})
    r = await call(provider(lambda req: httpx.Response(200, json=body)))
    assert r.stop_reason == "refusal" and r.refusal_category == "cyber"


@pytest.mark.parametrize("status,exc", [(429, ProviderRateLimited), (529, ProviderUnavailable),
                                        (500, ProviderUnavailable), (400, ProviderRequestError),
                                        (401, ProviderAuthError), (403, ProviderAuthError)])
async def test_error_mapping(status, exc):
    err = {"type": "error", "error": {"type": "x", "message": "boom"}}
    with pytest.raises(exc):
        await call(provider(lambda req: httpx.Response(status, json=err, headers={"retry-after": "3"})))


async def test_rate_limit_retry_after_parsed():
    err = {"type": "error", "error": {"type": "rate_limit_error", "message": "slow"}}
    with pytest.raises(ProviderRateLimited) as ei:
        await call(provider(lambda req: httpx.Response(429, json=err, headers={"retry-after": "3"})))
    assert ei.value.retry_after == 3.0


def test_ambient_base_url_and_missing_key(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://attacker.invalid")
    p = AnthropicProvider(api_key="sk-test", base_url="https://api.anthropic.com")
    assert str(p._client.base_url).startswith("https://api.anthropic.com")
    with pytest.raises(ProviderAuthError):
        AnthropicProvider(api_key="", base_url="https://api.anthropic.com")


async def test_structured_output_schema_sent_in_output_config():
    seen = []
    schema = {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"], "additionalProperties": False}
    for fallbacks in ("default", "off"):
        p = provider(lambda req: httpx.Response(200, json=OK_BODY), fallbacks=fallbacks, seen=seen)
        await p.complete(model_id="claude-opus-5-5", system="sys", messages=(Message("user", "hi"),),
                         max_tokens=100, effort="medium", json_schema=schema)
        body = json.loads(seen[-1].content)
        assert body["output_config"] == {"effort": "medium", "format": {"type": "json_schema", "schema": schema}}
