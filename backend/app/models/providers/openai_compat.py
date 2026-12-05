"""Generic OpenAI-compatible Chat Completions provider (ADR-018).

One implementation covers every service that speaks ``POST {base_url}/chat/completions`` with the OpenAI
request/response shape: OpenAI, Google Gemini (OpenAI-compatible endpoint), Groq, OpenRouter, DeepSeek,
Mistral, xAI, Together, Cerebras, and local servers (Ollama, LM Studio, vLLM). Presets live in
``app/models/providers/registry.py``; nothing here is specific to one vendor.

- Raw httpx, no retries: the router owns retries and records every attempt.
- The API key is sent only as ``Authorization: Bearer`` to the configured base URL, never logged.
- Capabilities differ per service, so they are configuration, not assumptions:
  ``json_mode`` (json_schema | json_object | none), ``reasoning_effort`` (send the effort or not) and
  ``max_tokens_param`` (OpenAI's newer models want ``max_completion_tokens``).
"""
from __future__ import annotations

import json
import re
from typing import Literal

import httpx

from app.core.logging import get_logger
from app.models.pricing import estimate_tokens
from app.models.providers.base import (
    ProviderAuthError, ProviderRateLimited, ProviderRequestError, ProviderUnavailable,
)
from app.models.types import Message, ProviderResponse, Usage

log = get_logger("openai_compat")

JsonMode = Literal["json_schema", "json_object", "none"]
_EFFORT = {"low": "low", "medium": "medium", "high": "high", "xhigh": "high", "max": "high"}
_THINK = re.compile(r"^\s*<think>.*?</think>\s*", re.DOTALL)
_FINISH = {"stop": "end_turn", "length": "max_tokens", "tool_calls": "tool_use", "content_filter": "refusal"}


def schema_instruction(schema: dict) -> str:
    return ("\n\nRespond with a single JSON object only (no prose, no code fence) that conforms to this JSON "
            f"Schema:\n{json.dumps(schema, separators=(',', ':'))}")


class OpenAICompatibleProvider:
    def __init__(self, *, name: str, base_url: str, api_key: str | None, timeout_s: float = 600.0,
                 json_mode: JsonMode = "json_schema", reasoning_effort: bool = False,
                 max_tokens_param: str = "max_tokens", require_key: bool = True,
                 client: httpx.AsyncClient | None = None):
        if require_key and not api_key:
            raise ProviderAuthError(f"API key for model provider {name!r} is not configured")
        self.name = name
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._json_mode = json_mode
        self._effort = reasoning_effort
        self._max_param = max_tokens_param
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        self._client = client or httpx.AsyncClient(timeout=httpx.Timeout(timeout_s, connect=15.0))
        self._headers = headers

    def build_body(self, *, model_id: str, system: str, messages: tuple[Message, ...], max_tokens: int,
                   effort: str | None, json_schema: dict | None) -> dict:
        if json_schema and self._json_mode != "json_schema":
            system = system + schema_instruction(json_schema)
        body: dict = {
            "model": model_id,
            "messages": [{"role": "system", "content": system}] + [{"role": m.role, "content": m.content} for m in messages],
            self._max_param: max_tokens,
        }
        if json_schema and self._json_mode == "json_schema":
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": "output", "schema": json_schema}}
        elif json_schema and self._json_mode == "json_object":
            body["response_format"] = {"type": "json_object"}
        if effort and self._effort:
            body["reasoning_effort"] = _EFFORT.get(effort, "medium")
        return body

    async def complete(self, *, model_id: str, system: str, messages: tuple[Message, ...],
                       max_tokens: int, effort: str | None, json_schema: dict | None = None) -> ProviderResponse:
        body = self.build_body(model_id=model_id, system=system, messages=messages, max_tokens=max_tokens,
                               effort=effort, json_schema=json_schema)
        try:
            resp = await self._client.post(self._url, json=body, headers=self._headers)
        except httpx.TimeoutException as e:
            raise ProviderUnavailable(f"{self.name}: timeout ({type(e).__name__})") from e
        except httpx.HTTPError as e:
            raise ProviderUnavailable(f"{self.name}: connection error ({type(e).__name__})") from e

        if resp.status_code >= 400:
            self._raise_for_status(resp)
        try:
            data = resp.json()
        except ValueError as e:
            raise ProviderUnavailable(f"{self.name}: non-JSON response (HTTP {resp.status_code})") from e
        if not isinstance(data, dict):
            raise ProviderUnavailable(f"{self.name}: unexpected response shape")
        if data.get("error") and not data.get("choices"):
            # Some gateways (e.g. OpenRouter) report upstream failures in a 200 body.
            err = data["error"] if isinstance(data["error"], dict) else {"message": str(data["error"])}
            code = err.get("code")
            msg = f"{self.name}: {str(err.get('message', 'error'))[:300]}"
            if code == 429:
                raise ProviderRateLimited(msg)
            if isinstance(code, int) and 400 <= code < 500 and code not in (408, 409):
                raise ProviderRequestError(msg, status=code)
            raise ProviderUnavailable(msg, status=code if isinstance(code, int) else None)
        choices = data.get("choices") or []
        if not choices:
            raise ProviderUnavailable(f"{self.name}: response has no choices")
        choice = choices[0] or {}
        msg = choice.get("message") or {}
        content = msg.get("content")
        if isinstance(content, list):          # some servers return content parts
            content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
        text = _THINK.sub("", content or "", count=1)
        finish = choice.get("finish_reason")
        stop = _FINISH.get(finish, finish)
        category = None
        if msg.get("refusal"):
            stop, category = "refusal", "refusal"
        elif finish == "content_filter":
            category = "content_filter"
        return ProviderResponse(text=text, usage=self._usage(data.get("usage"), system, messages, text),
                                model_id=str(data.get("model") or model_id), stop_reason=stop,
                                refusal_category=category)

    def _usage(self, u, system: str, messages: tuple[Message, ...], text: str) -> Usage:
        if not isinstance(u, dict) or "prompt_tokens" not in u:
            # Never record a free call for a paid model: estimate conservatively and say so.
            log.warning("model_usage_estimated", provider=self.name)
            est_in = estimate_tokens(system) + sum(estimate_tokens(m.content) for m in messages)
            return Usage(input_tokens=est_in, output_tokens=estimate_tokens(text))
        prompt = int(u.get("prompt_tokens") or 0)
        cached = int(((u.get("prompt_tokens_details") or {}).get("cached_tokens")) or 0)
        cached = min(cached, prompt)
        return Usage(input_tokens=prompt - cached, output_tokens=int(u.get("completion_tokens") or 0),
                     cache_read_tokens=cached)

    def _raise_for_status(self, resp: httpx.Response) -> None:
        code = resp.status_code
        try:
            err = resp.json().get("error")
            detail = err.get("message") if isinstance(err, dict) else str(err)
        except Exception:
            detail = resp.text
        msg = f"{self.name}: HTTP {code}: {str(detail or '')[:300]}"
        if code == 429:
            ra = resp.headers.get("retry-after")
            try:
                retry_after = float(ra) if ra else None
            except ValueError:
                retry_after = None
            raise ProviderRateLimited(msg, retry_after=retry_after)
        if code in (401, 403):
            raise ProviderAuthError(msg, status=code)
        if code >= 500 or code in (408, 409):
            raise ProviderUnavailable(msg, status=code)
        raise ProviderRequestError(msg, status=code)

    async def aclose(self) -> None:
        await self._client.aclose()
