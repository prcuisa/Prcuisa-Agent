"""Anthropic Messages API provider (anthropic==0.87.0, ADR-004).

- API key and base URL are always passed explicitly: the SDK would otherwise read ANTHROPIC_BASE_URL /
  credentials from the ambient environment.
- SDK retries are disabled (max_retries=0) so the router owns retries and records every attempt.
- Server-side refusal fallback (beta) is enabled by default; disable with MODEL_SERVER_FALLBACKS=off.
"""
from __future__ import annotations

import anthropic

from app.models.providers.base import (
    ProviderAuthError, ProviderRateLimited, ProviderRequestError, ProviderUnavailable,
)
from app.models.types import Message, ProviderResponse, Usage

FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, *, api_key: str, base_url: str, timeout_s: float = 600.0,
                 server_fallbacks: str = "default", client: anthropic.AsyncAnthropic | None = None):
        if not api_key:
            raise ProviderAuthError("ANTHROPIC_API_KEY is not configured")
        self._client = client or anthropic.AsyncAnthropic(
            api_key=api_key, base_url=base_url, max_retries=0, timeout=timeout_s)
        self._fallbacks = server_fallbacks

    async def complete(self, *, model_id: str, system: str, messages: tuple[Message, ...],
                       max_tokens: int, effort: str | None, json_schema: dict | None = None) -> ProviderResponse:
        kwargs: dict = {
            "model": model_id,
            "max_tokens": max_tokens,
            "system": system,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
        }
        output_config: dict = {}
        if effort:
            output_config["effort"] = effort
        if json_schema:
            output_config["format"] = {"type": "json_schema", "schema": json_schema}
        if output_config:
            kwargs["output_config"] = output_config
        try:
            if self._fallbacks != "off":
                resp = await self._client.beta.messages.create(
                    **kwargs, betas=[FALLBACK_BETA], extra_body={"fallbacks": self._fallbacks})
            else:
                resp = await self._client.messages.create(**kwargs)
        except anthropic.RateLimitError as e:
            ra = e.response.headers.get("retry-after") if e.response is not None else None
            raise ProviderRateLimited(str(e), retry_after=float(ra) if ra and ra.replace(".", "").isdigit() else None) from e
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as e:
            raise ProviderAuthError(str(e), status=e.status_code) from e
        except anthropic.APIStatusError as e:
            if e.status_code >= 500 or e.status_code in (408, 409, 529):
                raise ProviderUnavailable(str(e), status=e.status_code) from e
            raise ProviderRequestError(str(e), status=e.status_code) from e
        except (anthropic.APIConnectionError, anthropic.APITimeoutError) as e:
            raise ProviderUnavailable(str(e)) from e

        text = "".join(getattr(b, "text", "") for b in resp.content if getattr(b, "type", "") == "text")
        u = resp.usage
        category = None
        if resp.stop_reason == "refusal":
            # anthropic==0.87.0 has no typed stop_details on beta responses; it arrives as an extra field.
            details = getattr(resp, "stop_details", None) or (getattr(resp, "model_extra", None) or {}).get("stop_details")
            if isinstance(details, dict):
                category = details.get("category")
            elif details is not None:
                category = getattr(details, "category", None)
        return ProviderResponse(
            text=text,
            usage=Usage(input_tokens=u.input_tokens or 0, output_tokens=u.output_tokens or 0,
                        cache_read_tokens=getattr(u, "cache_read_input_tokens", 0) or 0,
                        cache_write_tokens=getattr(u, "cache_creation_input_tokens", 0) or 0),
            model_id=resp.model, stop_reason=resp.stop_reason, refusal_category=category,
        )
