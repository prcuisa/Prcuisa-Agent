from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest

from app.models.budget import AgentBudget, BudgetExceeded, period_starts
from app.models.circuit import CircuitBreaker
from app.models.pricing import PriceBook
from app.models.providers.base import (
    ProviderAuthError, ProviderRateLimited, ProviderRequestError, ProviderUnavailable,
)
from app.models.providers.scripted import ScriptedProvider
from app.models.router import ModelCallFailed
from app.models.types import CallContext, Message, ModelRequest, ProviderResponse, Usage
from tests.factories import ORG, make_router

AGENT = uuid4()
CTX = CallContext(organization_id=ORG, agent_id=AGENT, request_id="req-1")


def req(tier="default", text="hello", **kw):
    return ModelRequest(tier=tier, system="You are a test agent.", messages=(Message("user", text),), **kw)


def fixed(text="ok", inp=1000, out=500, stop="end_turn", model=None, category=None):
    return lambda m, s, msgs: ProviderResponse(text, Usage(inp, out), model or m, stop, category)


async def test_tier_maps_to_configured_model_and_effort():
    p = ScriptedProvider(fixed())
    router, usage, _ = make_router(p)
    r = await router.complete(CTX, req("strong"))
    assert p.calls[0]["model_id"] == "claude-opus-5-5" and p.calls[0]["effort"] == "high"
    r2 = await router.complete(CTX, req("lightweight"))
    assert r2.model_id == "claude-haiku-5-5" and p.calls[1]["effort"] == "low"
    assert r.tier == "strong" and r.attempts == 1


async def test_agent_model_override_wins():
    p = ScriptedProvider(fixed())
    router, *_ = make_router(p)
    await router.complete(CTX, req("default", model_id_override="claude-opus-5-5"))
    assert p.calls[0]["model_id"] == "claude-opus-5-5"


async def test_cost_is_deterministic_and_recorded():
    router, usage, _ = make_router(ScriptedProvider(fixed(inp=1_000_000, out=100_000)))
    r = await router.complete(CTX, req("default"))
    assert r.cost_usd == Decimal("3.000000")          # 1M x $2 + 0.1M x $10
    (_, rec), = usage.records
    assert rec.success and rec.model_id == "claude-sonnet-5-5" and rec.cost_usd == r.cost_usd
    assert rec.ctx.agent_id == AGENT and rec.ctx.request_id == "req-1" and rec.tier == "default"


def test_haiku_long_context_pricing():
    pb = PriceBook.from_settings(None)
    assert pb.cost("claude-haiku-5-5", Usage(100_000, 0)) == Decimal("0.010000")
    assert pb.cost("claude-haiku-5-5", Usage(100_001, 0)) == Decimal("0.050001")


async def test_retry_then_success_records_every_attempt():
    seq = iter([ProviderUnavailable("overloaded", status=529), "fine"])
    sleeps = []
    router, usage, _ = make_router(ScriptedProvider(lambda m, s, x: next(seq)), sleeps=sleeps)
    r = await router.complete(CTX, req())
    assert r.text == "fine" and r.attempts == 2 and len(sleeps) == 1
    assert [rec.success for _, rec in usage.records] == [False, True]
    assert "ProviderUnavailable" in usage.records[0][1].error


async def test_rate_limit_honours_retry_after():
    seq = iter([ProviderRateLimited("slow down", retry_after=7), "ok"])
    sleeps = []
    router, *_ = make_router(ScriptedProvider(lambda m, s, x: next(seq)), sleeps=sleeps)
    await router.complete(CTX, req())
    assert sleeps == [7]


async def test_bad_request_is_not_retried():
    router, usage, _ = make_router(ScriptedProvider(lambda m, s, x: ProviderRequestError("bad", status=400)))
    with pytest.raises(ModelCallFailed) as ei:
        await router.complete(CTX, req())
    assert ei.value.attempts == 1 and len(usage.records) == 1


async def test_auth_error_is_not_retried_or_downgraded():
    p = ScriptedProvider(lambda m, s, x: ProviderAuthError("invalid key", status=401))
    router, *_ = make_router(p)
    with pytest.raises(ModelCallFailed):
        await router.complete(CTX, req("strong"))
    assert len(p.calls) == 1


async def test_unavailable_model_steps_down_a_tier():
    def responder(model, s, x):
        return ProviderUnavailable("down") if model == "claude-opus-5-5" else "from sonnet"
    router, usage, _ = make_router(ScriptedProvider(responder), breaker=CircuitBreaker(failure_threshold=2))
    r = await router.complete(CTX, req("strong"))
    assert r.model_id == "claude-sonnet-5-5" and r.fallback_from == "claude-opus-5-5"
    assert any("fallback" in w for w in r.warnings)
    assert router.breaker.state()["claude-opus-5-5"] == "open"
    # next call skips the open circuit entirely
    p2 = await router.complete(CTX, req("strong"))
    assert p2.attempts == 1


async def test_fallback_can_be_disabled():
    router, *_ = make_router(ScriptedProvider(lambda m, s, x: ProviderUnavailable("down")), max_attempts=2)
    with pytest.raises(ModelCallFailed):
        await router.complete(CTX, req("strong", allow_tier_fallback=False))


async def test_refusal_is_reported_not_retried():
    p = ScriptedProvider(fixed(text="", stop="refusal", category="cyber"))
    router, usage, _ = make_router(p)
    r = await router.complete(CTX, req("strong"))
    assert r.refused and r.refusal_category == "cyber" and len(p.calls) == 1
    assert usage.records[0][1].success is False and usage.records[0][1].cost_usd > 0  # still billed


async def test_large_context_promotes_lightweight_tier():
    p = ScriptedProvider(fixed())
    router, *_ = make_router(p)
    r = await router.complete(CTX, req("lightweight", text="x" * 400_000))
    assert p.calls[0]["model_id"] == "claude-sonnet-5-5" and "routed to default" in r.warnings[0]


async def test_agent_daily_budget_blocks_call_and_audits():
    p = ScriptedProvider(fixed(inp=1_000_000, out=0))
    router, usage, audit = make_router(p)
    budget = AgentBudget(daily_usd=Decimal("2.10"), monthly_usd=Decimal("100"))
    await router.complete(CTX, req("default", max_tokens=1000), agent_budget=budget)   # spends $2.00
    with pytest.raises(BudgetExceeded) as ei:
        await router.complete(CTX, req("default", max_tokens=16000), agent_budget=budget)
    assert ei.value.scope == "agent daily" and len(p.calls) == 1
    assert audit.events[-1].result == "denied" and audit.events[-1].action == "model.call"


async def test_org_budget_applies_across_agents():
    router, *_ = make_router(ScriptedProvider(fixed(inp=1_000_000, out=0)), org_daily="2.5")
    await router.complete(CTX, req("default", max_tokens=100))       # spends $2.00
    other = CallContext(organization_id=ORG, agent_id=uuid4())
    with pytest.raises(BudgetExceeded, match="organization daily"):  # worst case $0.60 would exceed $2.50
        await router.complete(other, req("default", max_tokens=60_000))
    # A small call from the same other agent still fits ($2.00 spent + ~$0.001 reserve < $2.50).
    await router.complete(other, req("default", max_tokens=100))


async def test_task_cost_limit():
    task = uuid4()
    router, usage, _ = make_router(ScriptedProvider(fixed()))
    usage.tasks[task] = [Decimal("0.99"), Decimal("1.00")]
    with pytest.raises(BudgetExceeded, match="task"):
        await router.complete(CallContext(organization_id=ORG, task_id=task), req("strong", max_tokens=4000))


def test_budget_periods_use_jakarta_time():
    # 2026-12-05 18:30 UTC is 2026-12-06 01:30 in Jakarta (UTC+7): the day starts 2026-12-05 17:00 UTC.
    day, month = period_starts("Asia/Jakarta", datetime(2026, 12, 5, 18, 30, tzinfo=UTC))
    assert day == datetime(2026, 12, 5, 17, 0, tzinfo=UTC)
    assert month == datetime(2026, 11, 30, 17, 0, tzinfo=UTC)


def test_unknown_model_price_fails_fast():
    from app.models.router import ModelRouter, RouterConfig
    with pytest.raises(KeyError, match="no price"):
        ModelRouter(provider=ScriptedProvider(lambda *a: ""), config=RouterConfig({"strong": "mystery", "default": "claude-sonnet-5-5",
                                                       "lightweight": "claude-haiku-5-5"}, {}),
                    prices=PriceBook.from_settings(None), usage=None, budget=None, audit=None)


def test_circuit_breaker_half_opens_after_cooldown():
    now = [0.0]
    cb = CircuitBreaker(failure_threshold=2, cooldown_s=30, clock=lambda: now[0])
    cb.failure("m")
    cb.failure("m")
    assert not cb.available("m")
    now[0] = 31
    assert cb.available("m")          # trial request allowed
    cb.failure("m")
    assert not cb.available("m")      # one more failure re-opens immediately
