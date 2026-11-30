"""Provider list prices, used to enforce the spend cap. Checked 2026-11-28.

A model without a price here is refused: an unknown price cannot be capped.
"""

from dataclasses import dataclass
from decimal import Decimal

MILLION = Decimal(1_000_000)


@dataclass(frozen=True, slots=True)
class Price:
    """USD per million tokens."""

    input: Decimal
    output: Decimal
    cache_read: Decimal

    @property
    def cache_write(self) -> Decimal:
        return self.input * Decimal("1.25")


def _price(input_: str, output: str, cache_read: str) -> Price:
    return Price(Decimal(input_), Decimal(output), Decimal(cache_read))


PRICES: dict[str, Price] = {
    "claude-haiku-5-5": _price("0.10", "0.50", "0.01"),  # prompts up to MAX_INPUT_TOKENS
    "claude-sonnet-5-5": _price("2", "10", "0.10"),
    "claude-opus-5-5": _price("4", "20", "0.20"),
    # Voyage embeddings (docs.voyageai.com/pricing). The free token allowance is ignored, so
    # the cap counts every token as paid.
    "voyage-4-lite": _price("0.02", "0", "0"),
    # Only reached through the server-side fallback.
    "claude-opus-5": _price("5", "25", "0.50"),
    "claude-opus-4-8": _price("5", "25", "0.50"),
}
# Haiku 5.5 costs more above this prompt length; longer prompts are refused.
MAX_INPUT_TOKENS = 100_000
# Models whose requests opt into the server-side refusal fallback, and the priciest model it
# can route to.
FALLBACK_MODELS: dict[str, str] = {"claude-opus-5-5": "claude-opus-5"}


class UnknownModelError(Exception):
    pass


def price_for(model: str) -> Price:
    try:
        return PRICES[model]
    except KeyError:
        raise UnknownModelError(f"no price for model {model!r}") from None


@dataclass(frozen=True, slots=True)
class Usage:
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0


def cost(usage: Usage) -> Decimal:
    p = price_for(usage.model)
    return (
        usage.input_tokens * p.input
        + usage.output_tokens * p.output
        + usage.cache_read_tokens * p.cache_read
        + usage.cache_write_tokens * p.cache_write
    ) / MILLION


def worst_case_cost(model: str, input_tokens: int, max_tokens: int) -> Decimal:
    """The most one call can cost, including a fallback attempt where one is possible."""
    total = cost(Usage(model, input_tokens=input_tokens, output_tokens=max_tokens))
    fallback = FALLBACK_MODELS.get(model)
    if fallback:
        total += cost(Usage(fallback, input_tokens=input_tokens, output_tokens=max_tokens))
    return total
