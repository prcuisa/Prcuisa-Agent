"""Live verification against the configured model providers. May spend a tiny amount of money, so it requires --yes.

    uv run python -m app.cli.live_check --yes             # one call per tier (and per fallback) via its provider
    uv run python -m app.cli.live_check --yes --hermes    # plus one Hermes turn (no tools)

Uses in-memory accounting (no database needed). Prints model, tokens, cost and latency per call.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
import time
from decimal import Decimal
from pathlib import Path
from tempfile import mkdtemp
from uuid import uuid4

from app.agents.definitions import compose_system_prompt, load_definitions
from app.agents.registry import AgentProfile
from app.config import get_settings
from app.core.container import tier_models
from app.models.budget import AgentBudget, BudgetGuard
from app.models.pricing import PriceBook
from app.models.providers.registry import build_registry, configured_model_specs
from app.models.types import CallContext, Message
from app.repositories.memory import InMemoryUsageStore
from app.runtime.base import AgentRunRequest
from app.runtime.hermes import HermesRuntimeAdapter

PROMPT = "Reply with exactly the word OK and nothing else."


async def main(args) -> int:
    s = get_settings()
    prices = PriceBook.from_settings(s.model_pricing_json)
    registry = build_registry(s)
    labels = {m: t for t, m in tier_models(s).items()}
    ok = True
    for spec in configured_model_specs(s):
        label = labels.get(spec, "fallback")
        name, model = registry.resolve(spec)
        t0 = time.perf_counter()
        try:
            r = await registry.get(name).complete(model_id=model, system="You are a connectivity check.",
                                                  messages=(Message("user", PROMPT),), max_tokens=64, effort="low")
            key = spec if prices.known(spec) else model
            cost = prices.cost(key, r.usage) if prices.known(key) else ("0 (free)" if registry.is_free(spec) else "unpriced")
            print(f"PASS {label:<11} {name + ':' + r.model_id:<32} in={r.usage.input_tokens} out={r.usage.output_tokens} "
                  f"cost=${cost} {int((time.perf_counter()-t0)*1000)}ms reply={r.text.strip()[:40]!r}")
        except Exception as exc:
            ok = False
            print(f"FAIL {label:<11} {spec:<32} {type(exc).__name__}: {str(exc)[:200]}")
    if args.hermes and s.anthropic_api_key is None:
        ok = False
        print("FAIL hermes      ANTHROPIC_API_KEY is not set (Hermes runs only on Anthropic models)")
    elif args.hermes and not any(registry.resolve(m)[0] == "anthropic" for m in tier_models(s).values()):
        ok = False
        print("FAIL hermes      no tier is mapped to an Anthropic model (Hermes runs only on Anthropic models)")
    elif args.hermes:
        key = s.anthropic_api_key.get_secret_value()
        ant = {t: registry.resolve(m)[1] for t, m in tier_models(s).items() if registry.resolve(m)[0] == "anthropic"}
        defs = load_definitions(s.agents_dir)
        d = defs["arthur"]
        usage = InMemoryUsageStore()
        adapter = HermesRuntimeAdapter(
            api_key=key, base_url=s.anthropic_base_url, home_root=Path(mkdtemp(prefix="hermes-live-")),
            tier_models=ant, resolve=registry.resolve, prices=prices, usage=usage,
            budget=BudgetGuard(usage, org_daily_usd=Decimal(1), org_monthly_usd=Decimal(1), tz=s.timezone),
            max_iterations=2, run_timeout_s=120)
        profile = AgentProfile(id=uuid4(), organization_id=uuid4(), slug="arthur", name=d.name, status="idle",
                               tier="lightweight" if "lightweight" in ant else next(iter(ant)), model_id_override=None,
                               system_prompt=compose_system_prompt(s.agents_dir, "arthur"), hermes_toolsets=(),
                               budget=AgentBudget(Decimal(1), Decimal(1)), daily_run_limit=10, definition=d)
        r = await adapter.run(AgentRunRequest(ctx=CallContext(organization_id=profile.organization_id),
                                              agent=profile, user_message=PROMPT, max_tokens=64))
        status = "PASS" if r.completed else "FAIL"
        ok &= r.completed
        print(f"{status} hermes      {r.model_id:<20} in={r.usage.input_tokens} out={r.usage.output_tokens} "
              f"cost=${r.cost_usd} {r.duration_ms}ms reply={r.text.strip()[:40]!r} error={r.error}")
    return 0 if ok else 1


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--yes", action="store_true", help="confirm: this makes real, billed API calls")
    p.add_argument("--hermes", action="store_true", help="also run one Hermes turn")
    a = p.parse_args()
    if not a.yes:
        print("Refusing to make billed API calls without --yes", file=sys.stderr)
        sys.exit(2)
    sys.exit(asyncio.run(main(a)))
