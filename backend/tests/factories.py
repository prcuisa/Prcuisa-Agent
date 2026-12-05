from decimal import Decimal
from uuid import uuid4

from app.models.budget import BudgetGuard
from app.models.circuit import CircuitBreaker
from app.models.pricing import PriceBook
from app.models.router import ModelRouter, RouterConfig
from app.repositories.memory import InMemoryAuditSink, InMemoryUsageStore

TIERS = {"strong": "claude-opus-5-5", "default": "claude-sonnet-5-5", "lightweight": "claude-haiku-5-5"}
EFFORT = {"strong": "high", "default": "medium", "lightweight": "low"}
ORG = uuid4()


async def _nosleep(_s):
    return None


def make_router(provider, *, org_daily="20", org_monthly="400", breaker=None, max_attempts=3, sleeps=None):
    usage, audit = InMemoryUsageStore(), InMemoryAuditSink()

    async def sleep(s):
        if sleeps is not None:
            sleeps.append(s)

    router = ModelRouter(
        provider=provider, config=RouterConfig(TIERS, EFFORT, max_attempts_per_model=max_attempts),
        prices=PriceBook.from_settings(None), usage=usage,
        budget=BudgetGuard(usage, org_daily_usd=Decimal(org_daily), org_monthly_usd=Decimal(org_monthly), tz="Asia/Jakarta"),
        audit=audit, breaker=breaker or CircuitBreaker(), sleep=sleep)
    return router, usage, audit
