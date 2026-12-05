"""Phase 6 cost controls: budget reservations are atomic under concurrency, released after accounting,
and held for a run that may still be spending."""
import asyncio
from decimal import Decimal
from uuid import uuid4

import asyncpg
import pytest

from app.models.budget import AgentBudget, BudgetExceeded, BudgetGuard
from app.models.pricing import PriceBook, estimate_tokens
from app.models.providers.base import ProviderUnavailable
from app.models.types import CallContext, Message, ModelRequest, ProviderResponse, Usage
from app.repositories.usage import PgUsageStore, UsageRecord
from tests.factories import ORG, make_router


@pytest.fixture
async def pg(migrated_db):
    pool = await asyncpg.create_pool(migrated_db, min_size=2, max_size=12)
    org = await pool.fetchval("SELECT id FROM organizations WHERE slug='prcuisa'")
    agents = {r["slug"]: r["id"] for r in await pool.fetch("SELECT slug, id FROM agents")}
    yield pool, org, agents
    await pool.close()


async def _gather(n, fn):
    results = await asyncio.gather(*(fn() for _ in range(n)), return_exceptions=True)
    ok = [r for r in results if not isinstance(r, BaseException)]
    denied = [r for r in results if isinstance(r, BudgetExceeded)]
    assert len(ok) + len(denied) == n, [r for r in results if isinstance(r, BaseException) and not isinstance(r, BudgetExceeded)]
    return ok, denied


async def test_concurrent_reservations_never_overshoot_org_budget(pg):
    pool, org, _ = pg
    guard = BudgetGuard(PgUsageStore(pool), org_daily_usd=Decimal(5), org_monthly_usd=Decimal(100), tz="Asia/Jakarta")
    ok, denied = await _gather(20, lambda: guard.reserve(organization_id=org, reserve_usd=Decimal(1)))
    assert len(ok) == 5 and len(denied) == 15
    assert denied[0].scope == "organization daily"
    assert await pool.fetchval("SELECT sum(amount_usd) FROM budget_reservations") == 5
    for rid in ok:
        await guard.release(rid)
    assert await pool.fetchval("SELECT count(*) FROM budget_reservations") == 0

    # recorded spend and live reservations both count
    store = PgUsageStore(pool)
    await store.record(UsageRecord(ctx=CallContext(organization_id=org), provider="t", model_id="claude-haiku-5-5",
                                   tier="lightweight", usage=Usage(), cost_usd=Decimal("4.5"), duration_ms=1, success=True))
    with pytest.raises(BudgetExceeded):
        await guard.reserve(organization_id=org, reserve_usd=Decimal(1))
    rid = await guard.reserve(organization_id=org, reserve_usd=Decimal("0.4"))
    with pytest.raises(BudgetExceeded):
        await guard.reserve(organization_id=org, reserve_usd=Decimal("0.2"))      # 4.5 + 0.4 held + 0.2 > 5
    await guard.release(rid)


async def test_agent_and_task_scopes_are_atomic_too(pg):
    pool, org, agents = pg
    guard = BudgetGuard(PgUsageStore(pool), org_daily_usd=Decimal(100), org_monthly_usd=Decimal(100), tz="Asia/Jakarta")
    nova = agents["nova"]
    ok, denied = await _gather(10, lambda: guard.reserve(organization_id=org, agent_id=nova, reserve_usd=Decimal(1),
                                                          agent_budget=AgentBudget(Decimal(3), Decimal(50))))
    assert len(ok) == 3 and {d.scope for d in denied} == {"agent daily"}
    # another agent is not affected by Nova's reservations
    await guard.reserve(organization_id=org, agent_id=agents["echo"], reserve_usd=Decimal(1),
                        agent_budget=AgentBudget(Decimal(3), Decimal(50)))
    task = await pool.fetchval(
        """INSERT INTO tasks (organization_id, created_by_type, title, assigned_agent_id, cost_limit_usd)
           VALUES ($1, 'user', 't', $2, 2) RETURNING id""", org, nova)
    ok, denied = await _gather(6, lambda: guard.reserve(organization_id=org, task_id=task, reserve_usd=Decimal("0.75")))
    assert len(ok) == 2 and {d.scope for d in denied} == {"task"}


async def test_expired_reservations_stop_counting(pg):
    pool, org, _ = pg
    guard = BudgetGuard(PgUsageStore(pool), org_daily_usd=Decimal(1), org_monthly_usd=Decimal(10), tz="Asia/Jakarta")
    await pool.execute("INSERT INTO budget_reservations (organization_id, amount_usd, expires_at) VALUES ($1, 1, now() - interval '1 s')", org)
    await guard.reserve(organization_id=org, reserve_usd=Decimal("0.9"))   # the crashed worker's hold is gone
    assert await pool.fetchval("SELECT count(*) FROM budget_reservations WHERE expires_at <= now()") == 0


class SlowProvider:
    """Holds every call until released, so many router calls are in flight at once."""
    name = "slow"

    def __init__(self, fail=False):
        self.gate = asyncio.Event()
        self.in_flight = 0
        self.max_in_flight = 0
        self.fail = fail

    async def complete(self, *, model_id, system, messages, max_tokens, effort, json_schema=None):
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        await self.gate.wait()
        self.in_flight -= 1
        if self.fail:
            raise ProviderUnavailable("down")
        return ProviderResponse("ok", Usage(100, 10), model_id, "end_turn", None)


async def test_router_holds_reservations_while_calls_are_in_flight_and_releases_after():
    provider = SlowProvider()
    router, usage, audit = make_router(provider, org_daily="0.10")
    req = ModelRequest(tier="default", system="s", messages=(Message("user", "hi"),), max_tokens=2000)
    worst = PriceBook.from_settings(None).worst_case("claude-sonnet-5-5", estimate_tokens("s") + estimate_tokens("hi"), 2000)
    fits = int(Decimal("0.10") / worst)
    assert 1 < fits < 8
    calls = [asyncio.create_task(router.complete(CallContext(organization_id=ORG, agent_id=uuid4()), req)) for _ in range(8)]
    await asyncio.sleep(0.05)
    provider.gate.set()
    results = await asyncio.gather(*calls, return_exceptions=True)
    done = [r for r in results if not isinstance(r, BaseException)]
    assert provider.max_in_flight == len(done) == fits
    assert all(isinstance(r, BudgetExceeded) for r in results if isinstance(r, BaseException))
    assert usage.reservations == {}                      # all released once accounted
    assert sum(1 for e in audit.events if e.result == "denied") == 8 - fits


async def test_router_releases_reservation_when_the_call_fails():
    provider = SlowProvider(fail=True)
    provider.gate.set()
    router, usage, _ = make_router(provider, max_attempts=1)
    with pytest.raises(Exception):
        await router.complete(CallContext(organization_id=ORG), ModelRequest(
            tier="lightweight", system="s", messages=(Message("user", "hi"),)))
    assert usage.reservations == {}
