"""Central model router (ADR-003): the only path from agents to a model.

Responsibilities: tier -> model resolution, context-size routing, budget reservation, retries with
backoff, per-model circuit breaking with tier step-down and configured cross-provider fallbacks, refusal
handling, and a model_usage record for EVERY attempt (successful or not).

Models are named by spec, ``provider:model`` or a bare id of the default provider (ADR-018). Breaker state
and fallback chains are keyed by spec, so the same model id on two providers is two candidates.
"""
from __future__ import annotations

import asyncio
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from decimal import Decimal

from app.core.logging import get_logger
from app.models.budget import AgentBudget, BudgetExceeded, BudgetGuard
from app.models.circuit import CircuitBreaker
from app.models.pricing import PriceBook, estimate_tokens
from app.models.providers.base import ModelProvider, ProviderAuthError, ProviderError, ProviderRateLimited
from app.models.providers.registry import ProviderRegistry
from app.models.types import TIER_ORDER, CallContext, ModelRequest, ModelResult, Tier, Usage
from app.repositories.audit import AuditEvent, AuditSink
from app.repositories.usage import UsageRecord, UsageStore

log = get_logger("model_router")


class ModelCallFailed(Exception):
    def __init__(self, message: str, *, attempts: int, last_error: Exception | None = None):
        super().__init__(message)
        self.attempts, self.last_error = attempts, last_error


@dataclass(frozen=True)
class RouterConfig:
    tier_models: dict[Tier, str]
    tier_effort: dict[Tier, str | None]
    max_attempts_per_model: int = 3
    backoff_base_s: float = 1.0
    backoff_max_s: float = 20.0
    lightweight_max_input_tokens: int = 100_000
    fallbacks: tuple[str, ...] = ()          # specs tried after the tier chain (e.g. another provider)


class ModelRouter:
    def __init__(self, *, provider: ModelProvider | ProviderRegistry, config: RouterConfig, prices: PriceBook,
                 usage: UsageStore, budget: BudgetGuard, audit: AuditSink,
                 breaker: CircuitBreaker | None = None,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep):
        self._registry = provider if isinstance(provider, ProviderRegistry) else ProviderRegistry.single(provider)
        self._cfg = config
        self._prices = prices
        self._usage = usage
        self._budget = budget
        self._audit = audit
        self._breaker = breaker or CircuitBreaker()
        self._sleep = sleep
        for spec in self.model_specs:
            self._price_key(spec)  # fail fast at startup if a configured model has no price

    @property
    def model_specs(self) -> list[str]:
        tiers = list(self._cfg.tier_models.values())
        return tiers + [f for f in self._cfg.fallbacks if f not in tiers]

    @property
    def registry(self) -> ProviderRegistry:
        return self._registry

    def _price_key(self, spec: str) -> str:
        """The PriceBook entry for a spec: the spec itself, its bare model id, or 0 for a free model."""
        if self._prices.known(spec):
            return spec
        _, model = self._registry.resolve(spec)
        if self._prices.known(model):
            return model
        if self._registry.is_free(spec):
            self._prices.add_free(spec)
            return spec
        self._prices.get(spec)  # raises with a helpful message
        return spec

    # ------------------------------------------------------------------ resolution
    def _tier_of(self, model_id: str) -> Tier | None:
        return next((t for t, m in self._cfg.tier_models.items() if m == model_id), None)

    def plan(self, req: ModelRequest) -> tuple[list[tuple[str, Tier]], list[str]]:
        """Ordered (model, tier) candidates + routing warnings."""
        warnings: list[str] = []
        tier = req.tier
        est_in = estimate_tokens(req.system) + sum(estimate_tokens(m.content) for m in req.messages)
        if tier == "lightweight" and est_in > self._cfg.lightweight_max_input_tokens:
            tier = "default"
            warnings.append(f"context ~{est_in} tokens exceeds lightweight limit; routed to default tier")
        primary = req.model_id_override or self._cfg.tier_models[tier]
        primary_tier = self._tier_of(primary) or tier
        chain: list[tuple[str, Tier]] = [(primary, primary_tier)]
        if req.allow_tier_fallback:
            start = TIER_ORDER.index(primary_tier)
            for t in TIER_ORDER[start + 1:]:
                m = self._cfg.tier_models[t]
                if m not in (c[0] for c in chain):
                    chain.append((m, t))
            for m in self._cfg.fallbacks:
                if m not in (c[0] for c in chain):
                    chain.append((m, primary_tier))
        return chain, warnings

    # ------------------------------------------------------------------ main entry
    async def complete(self, ctx: CallContext, req: ModelRequest,
                       agent_budget: AgentBudget | None = None) -> ModelResult:
        chain, warnings = self.plan(req)
        est_in = estimate_tokens(req.system) + sum(estimate_tokens(m.content) for m in req.messages)
        attempts = 0
        last_error: Exception | None = None
        primary_model = chain[0][0]

        candidates = [c for c in chain if self._breaker.available(c[0])] or chain[:1]
        for idx, (model_id, tier) in enumerate(candidates):
            prov_name, bare = self._registry.resolve(model_id)
            price_key = self._price_key(model_id)
            reserve = self._prices.worst_case(price_key, est_in, req.max_tokens)
            try:
                reservation = await self._budget.reserve(organization_id=ctx.organization_id, reserve_usd=reserve,
                                                         agent_id=ctx.agent_id, agent_budget=agent_budget,
                                                         task_id=ctx.task_id)
            except BudgetExceeded as exc:
                await self._audit.write(AuditEvent(
                    organization_id=ctx.organization_id, actor_type="agent" if ctx.agent_id else "system",
                    actor_id=ctx.agent_id, agent_id=ctx.agent_id, task_id=ctx.task_id,
                    action="model.call", result="denied",
                    detail={"reason": str(exc), "scope": exc.scope, "model": model_id}))
                raise

            try:
                for n in range(self._cfg.max_attempts_per_model):
                    attempts += 1
                    start = time.perf_counter()
                    try:
                        provider = self._registry.get(prov_name)
                        resp = await provider.complete(
                            model_id=bare, system=req.system, messages=req.messages,
                            max_tokens=req.max_tokens, effort=self._cfg.tier_effort.get(tier),
                            json_schema=req.json_schema)
                    except ProviderError as exc:
                        dur = int((time.perf_counter() - start) * 1000)
                        last_error = exc
                        await self._record(ctx, prov_name, bare, tier, Usage(), Decimal(0), dur, False,
                                           f"{type(exc).__name__}: {exc}")
                        other = [c for c in candidates[idx + 1:] if self._registry.resolve(c[0])[0] != prov_name]
                        if isinstance(exc, ProviderAuthError) and other:
                            # Credentials are per provider: another provider may still serve the request.
                            log.warning("model_provider_auth_failed", provider=prov_name, model=bare)
                            break
                        if not exc.retryable:
                            raise ModelCallFailed(f"{model_id}: {exc}", attempts=attempts, last_error=exc) from exc
                        self._breaker.failure(model_id)
                        log.warning("model_retryable_error", model=model_id, attempt=n + 1, error=str(exc)[:300])
                        if not self._breaker.available(model_id) or n == self._cfg.max_attempts_per_model - 1:
                            break  # move on to the next candidate
                        await self._sleep(self._backoff(n, exc))
                        continue

                    dur = int((time.perf_counter() - start) * 1000)
                    served = resp.model_id or bare
                    use_served = served != bare and self._prices.known(served) and not self._registry.is_free(model_id)
                    cost = self._prices.cost(served if use_served else price_key, resp.usage)
                    refused = resp.stop_reason == "refusal"
                    await self._record(ctx, prov_name, served, tier, resp.usage, cost, dur, not refused,
                                       f"refusal: {resp.refusal_category}" if refused else None)
                    self._breaker.success(model_id)
                    if model_id != primary_model:
                        warnings.append(f"served by fallback model {model_id} (primary {primary_model} unavailable)")
                    return ModelResult(
                        text=resp.text, model_id=served, tier=tier, usage=resp.usage, cost_usd=cost, duration_ms=dur,
                        attempts=attempts, stop_reason=resp.stop_reason, refused=refused,
                        refusal_category=resp.refusal_category,
                        fallback_from=primary_model if model_id != primary_model else None, warnings=warnings)
            finally:
                await self._budget.release(reservation)   # after usage is recorded

        raise ModelCallFailed(f"all candidate models failed ({', '.join(m for m, _ in candidates)})",
                              attempts=attempts, last_error=last_error)

    def _backoff(self, n: int, exc: ProviderError) -> float:
        if isinstance(exc, ProviderRateLimited) and exc.retry_after:
            return min(exc.retry_after, self._cfg.backoff_max_s)
        return min(self._cfg.backoff_base_s * (2 ** n) * (0.5 + random.random()), self._cfg.backoff_max_s)

    async def _record(self, ctx, provider, model_id, tier, usage, cost, dur, success, error) -> None:
        try:
            await self._usage.record(UsageRecord(ctx=ctx, provider=provider, model_id=model_id,
                                                 tier=tier, usage=usage, cost_usd=cost, duration_ms=dur,
                                                 success=success, error=error))
        except Exception as exc:  # accounting failure must be loud but must not lose the model result
            log.error("usage_record_failed", error=str(exc), model=model_id, cost=str(cost))

    @property
    def breaker(self) -> CircuitBreaker:
        return self._breaker
