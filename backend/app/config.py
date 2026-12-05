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
    default_model_provider: Literal["anthropic"] = "anthropic"
    default_model_id: str = "claude-sonnet-5-5"
    lightweight_model_id: str = "claude-haiku-5-5"
    strong_model_id: str = "claude-opus-5-5"
    anthropic_api_key: SecretStr | None = None
    # Explicit on purpose: the Anthropic SDK otherwise reads ANTHROPIC_BASE_URL from the ambient environment.
    anthropic_base_url: str = Field(default="https://api.anthropic.com", alias="PRCUISA_ANTHROPIC_BASE_URL")

    # Global cost guard rails (USD)
    org_daily_budget_usd: float = 20.0
    org_monthly_budget_usd: float = 400.0

    # Telegram
    telegram_ceo_user_id: int | None = None
    telegram_allowed_user_ids: str = ""        # comma-separated extra non-admin users (optional)
    public_api_base_url: str = "https://api.prcuisa.com"

    # Supabase (dashboard auth)
    supabase_url: str | None = None
    supabase_jwt_secret: SecretStr | None = None
    supabase_jwks_url: str | None = None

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
