"""Application settings. All configuration comes from environment variables (see infra/.env.example).

Secrets are typed as SecretStr so they never appear in logs or reprs.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

AGENT_SLUGS = ("arthur", "athena", "nova", "atlas", "pixel", "echo", "mercury", "sage", "orbit", "ledger")
REPO_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore", case_sensitive=False)

    environment: Literal["development", "test", "staging", "production"] = "development"
    log_level: str = "INFO"
    organization_slug: str = "prcuisa"
    timezone: str = "Asia/Jakarta"
    agents_dir: Path = REPO_ROOT / "agents"

    # Infrastructure
    database_url: SecretStr | None = None
    redis_url: str = "redis://localhost:6379/0"

    # Model routing (ADR-003). IDs are configuration, never hard-coded in agent code.
    # A model id is "provider:model" (e.g. groq:llama-3.3-70b-versatile) or a bare id of the default provider
    # (ADR-018). Providers: anthropic, openai, gemini, groq, openrouter, deepseek, mistral, xai, together,
    # cerebras, ollama, lmstudio, plus any OpenAI-compatible service declared in MODEL_PROVIDERS_JSON.
    default_model_provider: str = "anthropic"
    default_model_id: str = "claude-sonnet-5-5"
    lightweight_model_id: str = "claude-haiku-5-5"
    strong_model_id: str = "claude-opus-5-5"
    model_fallbacks: str = ""                      # comma-separated specs tried after the tier step-down chain
    model_providers_json: str | None = None        # override presets / add OpenAI-compatible providers
    anthropic_api_key: SecretStr | None = None
    # Explicit on purpose: the Anthropic SDK otherwise reads ANTHROPIC_BASE_URL from the ambient environment.
    anthropic_base_url: str = Field(default="https://api.anthropic.com", alias="PRCUISA_ANTHROPIC_BASE_URL")
    openai_api_key: SecretStr | None = None
    gemini_api_key: SecretStr | None = None
    groq_api_key: SecretStr | None = None
    openrouter_api_key: SecretStr | None = None
    deepseek_api_key: SecretStr | None = None
    mistral_api_key: SecretStr | None = None
    xai_api_key: SecretStr | None = None
    together_api_key: SecretStr | None = None
    cerebras_api_key: SecretStr | None = None
    ollama_base_url: str = "http://localhost:11434/v1"
    lmstudio_base_url: str = "http://localhost:1234/v1"

    model_effort_strong: str | None = "high"
    model_effort_default: str | None = "medium"
    model_effort_lightweight: str | None = "low"
    model_pricing_json: str | None = None          # optional overrides, see app/models/pricing.py
    model_server_fallbacks: str = "default"        # Anthropic server-side refusal fallback; "off" to disable
    model_max_attempts: int = Field(default=3, ge=1, le=6)
    model_timeout_s: float = Field(default=600.0, ge=10, le=3600)
    lightweight_max_input_tokens: int = 100_000

    # Hermes runtime (ADR-002)
    hermes_enabled: bool = True
    hermes_home_root: Path = Path("/data/hermes")
    hermes_max_iterations: int = Field(default=12, ge=1, le=50)
    hermes_run_timeout_s: float = Field(default=600.0, ge=10, le=3600)
    hermes_run_reserve_usd: float = Field(default=0.50, ge=0)   # budget reserved before a Hermes run
    # Workspace tools (file/terminal) execute inside this container. Keep OFF until a sandboxed
    # execution environment exists (Phase 6).
    hermes_allow_workspace_tools: bool = False

    # Task engine + worker (Phase 4)
    worker_embedded: bool = True                    # run the worker loop inside the API process
    worker_concurrency: int = Field(default=4, ge=1, le=64)
    worker_sweep_interval_s: float = Field(default=5.0, ge=0.5, le=300)
    worker_reclaim_idle_s: float = Field(default=1200.0, ge=30, le=86400)
    # Dashboard API rate limits per user (token bucket in Redis; 0 disables). A dashboard page makes ~3-5 reads.
    api_read_rate_per_minute: int = Field(default=600, ge=0, le=100_000)
    api_read_burst: int = Field(default=120, ge=1, le=10_000)
    api_write_rate_per_minute: int = Field(default=30, ge=0, le=10_000)
    api_write_burst: int = Field(default=10, ge=1, le=1_000)
    # Scheduler (ADR-010): fires enabled scheduled_jobs from the worker. Jobs themselves are disabled by default.
    scheduler_enabled: bool = True
    scheduler_interval_s: float = Field(default=30.0, ge=5, le=3600)
    task_tree_cost_limit_usd: float = Field(default=2.0, ge=0.01, le=1000)   # per CEO request, all subtasks
    task_subtask_cost_limit_usd: float = Field(default=0.75, ge=0.01, le=1000)
    task_max_tree_tasks: int = Field(default=20, ge=2, le=200)
    task_retry_base_s: float = Field(default=10.0, ge=0.0, le=3600)
    approval_ttl_hours: int = Field(default=72, ge=1, le=720)

    # Monitoring + alerts (Phase 7). The worker evaluates these; alerts go to the CEO through the coordinator bot.
    alerts_enabled: bool = True
    alert_check_interval_s: float = Field(default=60.0, ge=10, le=3600)
    alert_renotify_hours: float = Field(default=6.0, ge=0.25, le=168)
    alert_model_errors_15m: int = Field(default=5, ge=1, le=10_000)
    alert_telegram_failures_15m: int = Field(default=3, ge=1, le=10_000)
    alert_failed_tasks_1h: int = Field(default=3, ge=1, le=10_000)
    alert_queue_age_minutes: float = Field(default=10.0, ge=1, le=1440)
    alert_queue_backlog: int = Field(default=100, ge=1, le=1_000_000)
    alert_cost_warn_pct: float = Field(default=80.0, ge=1, le=100)

    # Global cost guard rails (USD)
    org_daily_budget_usd: float = 20.0
    org_monthly_budget_usd: float = 400.0

    # Telegram
    telegram_ceo_user_id: int | None = None
    telegram_allowed_user_ids: str = ""        # comma-separated extra non-admin users (optional)
    public_api_base_url: str = "https://api.prcuisa.com"
    organization_slug: str = Field(default="prcuisa", alias="PRCUISA_ORGANIZATION_SLUG")
    telegram_api_base_url: str = "https://api.telegram.org"
    telegram_rate_limit_per_minute: int = Field(default=12, ge=1, le=600)   # per user, per bot
    telegram_rate_limit_burst: int = Field(default=5, ge=1, le=100)
    telegram_max_body_bytes: int = Field(default=1_000_000, ge=10_000, le=10_000_000)
    telegram_reply_max_chunks: int = Field(default=8, ge=1, le=50)
    telegram_send_timeout_s: float = Field(default=15.0, ge=1, le=120)

    # Supabase (dashboard auth)
    supabase_url: str | None = None
    supabase_jwt_secret: SecretStr | None = None
    supabase_jwks_url: str | None = None
    supabase_jwt_audience: str = "authenticated"
    require_mfa_for_writes: bool = True        # dashboard writes need aal2 (TOTP) sessions

    # n8n
    n8n_base_url: str | None = None
    n8n_webhook_secret: SecretStr | None = None

    # CORS for the dashboard
    cors_origins: str = "http://localhost:3000"

    @field_validator("telegram_allowed_user_ids")
    @classmethod
    def _ids_are_numeric(cls, v: str) -> str:
        for part in filter(None, (p.strip() for p in v.split(","))):
            if not part.isdigit():
                raise ValueError("TELEGRAM_ALLOWED_USER_IDS must be comma-separated numeric IDs")
        return v

    @property
    def allowed_telegram_user_ids(self) -> frozenset[int]:
        ids = {int(p) for p in self.telegram_allowed_user_ids.split(",") if p.strip()}
        if self.telegram_ceo_user_id:
            ids.add(self.telegram_ceo_user_id)
        return frozenset(ids)

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
