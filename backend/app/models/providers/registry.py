"""Model provider registry (ADR-018): which services exist, how a model spec names one, and how each is built.

A model spec is ``provider:model`` (``groq:llama-3.3-70b-versatile``, ``openrouter:meta-llama/llama-3.3-70b-instruct:free``,
``ollama:qwen3:8b``) or a bare model id, which belongs to ``DEFAULT_MODEL_PROVIDER``. Only a *known* provider
name counts as a prefix, so bare ids that contain a colon still work. Splitting is on the first colon.

Presets are starting points that can be overridden (or extended with custom providers) in
``MODEL_PROVIDERS_JSON``; their capability flags are conservative defaults, not live-verified guarantees.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, replace
from urllib.parse import urlparse

from app.models.providers.base import ModelProvider, ProviderAuthError


@dataclass(frozen=True)
class ProviderSpec:
    name: str
    kind: str                       # "anthropic" | "openai_compat"
    base_url: str
    key_env: str | None             # env var holding the key (None: no key, e.g. local servers)
    json_mode: str = "json_schema"
    reasoning_effort: bool = False
    max_tokens_param: str = "max_tokens"
    free: bool = False              # every model costs 0 (local inference); otherwise prices are required
    free_suffix: str | None = None  # model ids with this suffix cost 0 (OpenRouter ":free" variants)

    @property
    def local(self) -> bool:
        host = urlparse(self.base_url).hostname or ""
        return host in ("localhost", "127.0.0.1", "::1", "host.docker.internal") or (bool(host) and "." not in host)


PRESETS: dict[str, ProviderSpec] = {p.name: p for p in (
    ProviderSpec("anthropic", "anthropic", "https://api.anthropic.com", "ANTHROPIC_API_KEY"),
    ProviderSpec("openai", "openai_compat", "https://api.openai.com/v1", "OPENAI_API_KEY",
                 reasoning_effort=True, max_tokens_param="max_completion_tokens"),
    ProviderSpec("gemini", "openai_compat", "https://generativelanguage.googleapis.com/v1beta/openai", "GEMINI_API_KEY"),
    ProviderSpec("groq", "openai_compat", "https://api.groq.com/openai/v1", "GROQ_API_KEY", json_mode="json_object"),
    ProviderSpec("openrouter", "openai_compat", "https://openrouter.ai/api/v1", "OPENROUTER_API_KEY",
                 json_mode="none", free_suffix=":free"),
    ProviderSpec("deepseek", "openai_compat", "https://api.deepseek.com", "DEEPSEEK_API_KEY", json_mode="json_object"),
    ProviderSpec("mistral", "openai_compat", "https://api.mistral.ai/v1", "MISTRAL_API_KEY"),
    ProviderSpec("xai", "openai_compat", "https://api.x.ai/v1", "XAI_API_KEY"),
    ProviderSpec("together", "openai_compat", "https://api.together.xyz/v1", "TOGETHER_API_KEY", json_mode="json_object"),
    ProviderSpec("cerebras", "openai_compat", "https://api.cerebras.ai/v1", "CEREBRAS_API_KEY", json_mode="json_object"),
    ProviderSpec("ollama", "openai_compat", "http://localhost:11434/v1", None, free=True),
    ProviderSpec("lmstudio", "openai_compat", "http://localhost:1234/v1", None, free=True),
)}

_NAME = re.compile(r"^[a-z][a-z0-9_-]{1,30}$")
# Custom providers may only read variables that look like model API keys, never e.g. DATABASE_URL.
_KEY_ENV = re.compile(r"^[A-Z][A-Z0-9_]*_API_KEY$")
_FIELDS = {"base_url", "api_key_env", "json_mode", "reasoning_effort", "max_tokens_param", "free", "free_suffix"}


def provider_specs(settings) -> dict[str, ProviderSpec]:
    """Presets + MODEL_PROVIDERS_JSON overrides/additions + the explicit base-URL settings."""
    specs = dict(PRESETS)
    specs["anthropic"] = replace(specs["anthropic"], base_url=settings.anthropic_base_url)
    specs["ollama"] = replace(specs["ollama"], base_url=settings.ollama_base_url)
    specs["lmstudio"] = replace(specs["lmstudio"], base_url=settings.lmstudio_base_url)
    raw = json.loads(settings.model_providers_json) if settings.model_providers_json else {}
    if not isinstance(raw, dict):
        raise ValueError("MODEL_PROVIDERS_JSON must be a JSON object of {name: {...}}")
    for name, cfg in raw.items():
        if not _NAME.match(name) or not isinstance(cfg, dict):
            raise ValueError(f"MODEL_PROVIDERS_JSON: invalid provider entry {name!r}")
        unknown = set(cfg) - _FIELDS
        if unknown:
            raise ValueError(f"MODEL_PROVIDERS_JSON[{name}]: unknown fields {sorted(unknown)}")
        key_env = cfg.get("api_key_env")
        if key_env is not None and not _KEY_ENV.match(key_env):
            raise ValueError(f"MODEL_PROVIDERS_JSON[{name}].api_key_env must look like NAME_API_KEY")
        if cfg.get("json_mode", "json_schema") not in ("json_schema", "json_object", "none"):
            raise ValueError(f"MODEL_PROVIDERS_JSON[{name}].json_mode must be json_schema, json_object or none")
        base = specs.get(name)
        if base is None:
            if "base_url" not in cfg:
                raise ValueError(f"MODEL_PROVIDERS_JSON[{name}]: a new provider needs base_url")
            base = ProviderSpec(name, "openai_compat", cfg["base_url"], None)
        elif base.kind == "anthropic":
            raise ValueError("MODEL_PROVIDERS_JSON cannot redefine anthropic; use PRCUISA_ANTHROPIC_BASE_URL")
        changes = {k: v for k, v in cfg.items() if k in _FIELDS - {"api_key_env"}}
        if "api_key_env" in cfg:
            changes["key_env"] = key_env
        specs[name] = replace(base, **changes)
    return specs


def api_key(spec: ProviderSpec, settings) -> str | None:
    if spec.key_env is None:
        return None
    field = spec.key_env.lower()
    if hasattr(settings, field):                     # declared settings (ANTHROPIC_API_KEY, OPENAI_API_KEY, ...)
        v = getattr(settings, field)
        return v.get_secret_value() if v is not None else None
    return os.environ.get(spec.key_env) or None      # custom providers (name validated by _KEY_ENV)


def split_spec(spec: str, known: set[str] | dict, default: str) -> tuple[str, str]:
    head, sep, rest = spec.partition(":")
    if sep and head in known and rest:
        return head, rest
    return default, spec


class ProviderRegistry:
    """Resolves model specs to (provider, model id). Providers are built lazily on first use."""

    def __init__(self, specs: dict[str, ProviderSpec], default: str, factory, providers: dict | None = None):
        if default not in specs:
            raise ValueError(f"DEFAULT_MODEL_PROVIDER {default!r} is not a known provider ({', '.join(sorted(specs))})")
        self.specs, self.default, self._factory = specs, default, factory
        self._built: dict[str, ModelProvider] = dict(providers or {})

    @classmethod
    def single(cls, provider: ModelProvider) -> "ProviderRegistry":
        """A registry with one provider for every spec (tests and offline scenarios)."""
        spec = ProviderSpec(provider.name, "test", "", None)
        return cls({provider.name: spec}, provider.name, None, {provider.name: provider})

    def resolve(self, spec: str) -> tuple[str, str]:
        return split_spec(spec, self.specs, self.default)

    def provider_spec(self, name: str) -> ProviderSpec:
        return self.specs[name]

    def get(self, name: str) -> ModelProvider:
        if name not in self._built:
            self._built[name] = self._factory(self.specs[name])
        return self._built[name]

    def is_free(self, spec: str) -> bool:
        name, model = self.resolve(spec)
        p = self.specs[name]
        return p.free or bool(p.free_suffix and model.endswith(p.free_suffix))

    def names_in_use(self, model_specs) -> list[str]:
        return sorted({self.resolve(m)[0] for m in model_specs})


def build_registry(settings, providers: dict | None = None) -> ProviderRegistry:
    from app.models.providers.anthropic import AnthropicProvider
    from app.models.providers.openai_compat import OpenAICompatibleProvider

    specs = provider_specs(settings)

    def factory(p: ProviderSpec) -> ModelProvider:
        key = api_key(p, settings)
        if p.kind == "anthropic":
            if not key:
                raise ProviderAuthError("ANTHROPIC_API_KEY is not configured")
            return AnthropicProvider(api_key=key, base_url=p.base_url, timeout_s=settings.model_timeout_s,
                                     server_fallbacks=settings.model_server_fallbacks)
        return OpenAICompatibleProvider(name=p.name, base_url=p.base_url, api_key=key, timeout_s=settings.model_timeout_s,
                                        json_mode=p.json_mode, reasoning_effort=p.reasoning_effort,
                                        max_tokens_param=p.max_tokens_param, require_key=p.key_env is not None)

    return ProviderRegistry(specs, settings.default_model_provider, factory, providers)


def configured_model_specs(settings) -> list[str]:
    tiers = [settings.strong_model_id, settings.default_model_id, settings.lightweight_model_id]
    return tiers + [m for m in fallback_specs(settings) if m not in tiers]


def fallback_specs(settings) -> list[str]:
    return [m.strip() for m in (settings.model_fallbacks or "").split(",") if m.strip()]
