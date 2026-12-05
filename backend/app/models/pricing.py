"""Deterministic cost calculation. Prices are configuration (USD per million tokens), not logic."""
from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from app.models.types import Usage

MILLION = Decimal(1_000_000)


@dataclass(frozen=True)
class ModelPrice:
    input: Decimal
    output: Decimal
    cache_read: Decimal
    cache_write: Decimal
    # Some models charge more above an input-size threshold (e.g. Haiku 5.5 above 100K prompt tokens).
    long_context_threshold: int | None = None
    long_input: Decimal | None = None
    long_output: Decimal | None = None


def _p(i, o, cr, cw, thr=None, li=None, lo=None) -> ModelPrice:
    d = lambda x: None if x is None else Decimal(str(x))  # noqa: E731
    return ModelPrice(d(i), d(o), d(cr), d(cw), thr, d(li), d(lo))


# Anthropic first-party list prices, verified 2026-12-05 (cache write = 1.25x input for 5-minute TTL).
DEFAULT_PRICES: dict[str, ModelPrice] = {
    "claude-opus-5-5": _p(4.00, 20.00, 0.20, 5.00),
    "claude-sonnet-5-5": _p(2.00, 10.00, 0.10, 2.50),
    "claude-haiku-5-5": _p(0.10, 0.50, 0.01, 0.125, thr=100_000, li=0.50, lo=2.50),
}


class PriceBook:
    def __init__(self, prices: dict[str, ModelPrice]):
        self._prices = dict(prices)

    @classmethod
    def from_settings(cls, override_json: str | None) -> "PriceBook":
        prices = dict(DEFAULT_PRICES)
        if override_json:
            for model, v in json.loads(override_json).items():
                prices[model] = _p(v["input"], v["output"], v.get("cache_read", v["input"] * 0.1),
                                   v.get("cache_write", v["input"] * 1.25), v.get("long_context_threshold"),
                                   v.get("long_input"), v.get("long_output"))
        return cls(prices)

    def add_free(self, model_id: str) -> None:
        """Zero price for a model that costs nothing per token (local inference, provider free variants)."""
        self._prices.setdefault(model_id, _p(0, 0, 0, 0))

    def known(self, model_id: str) -> bool:
        return model_id in self._prices

    def get(self, model_id: str) -> ModelPrice:
        try:
            return self._prices[model_id]
        except KeyError:
            raise KeyError(f"no price configured for model {model_id!r}; add it to MODEL_PRICING_JSON") from None

    def cost(self, model_id: str, usage: Usage) -> Decimal:
        p = self.get(model_id)
        total_in = usage.input_tokens + usage.cache_read_tokens + usage.cache_write_tokens
        long = p.long_context_threshold is not None and total_in > p.long_context_threshold
        inp = p.long_input if long and p.long_input is not None else p.input
        out = p.long_output if long and p.long_output is not None else p.output
        cost = (Decimal(usage.input_tokens) * inp + Decimal(usage.output_tokens) * out
                + Decimal(usage.cache_read_tokens) * p.cache_read
                + Decimal(usage.cache_write_tokens) * p.cache_write) / MILLION
        return cost.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)

    def worst_case(self, model_id: str, est_input_tokens: int, max_tokens: int) -> Decimal:
        """Upper bound used to reserve budget before a call."""
        return self.cost(model_id, Usage(input_tokens=est_input_tokens, output_tokens=max_tokens))


def estimate_tokens(text: str) -> int:
    """Conservative estimate (~3.5 chars/token) for pre-flight budget checks; never used for billing."""
    return max(1, int(len(text) / 3.5) + 8)
