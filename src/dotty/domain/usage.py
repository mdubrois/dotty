"""Token usage, usage totals and context measurement."""

from __future__ import annotations

# system imports
from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING

# third-party imports
from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:
    # local imports
    from dotty.domain.messages import Message


class TokenUsage(BaseModel):
    """Tokens consumed by one node or one model call.

    Cached and reasoning tokens are already part of the first two counts.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    input_tokens: int
    output_tokens: int
    cached_input_tokens: int = 0
    reasoning_tokens: int = 0
    cost: float | None = None
    model: str | None = None
    estimated: bool = False


class UsageTotals(BaseModel):
    """Totals, per model and per category."""

    model_config = ConfigDict(frozen=True)

    total: TokenUsage
    per_model: dict[str, TokenUsage] = Field(default_factory=dict)
    per_category: dict[str, TokenUsage] = Field(default_factory=dict)


class UsageReport(BaseModel):
    """What a run spent, apart from what earlier runs had consumed."""

    model_config = ConfigDict(frozen=True)

    spent: UsageTotals
    from_cache: UsageTotals


def zero_usage(model: str | None = None) -> TokenUsage:
    """Return a usage of nothing."""
    return TokenUsage(input_tokens=0, output_tokens=0, model=model)


def sum_usage(usages: Iterable[TokenUsage]) -> TokenUsage:
    """Add usages. The model is kept only when they all share it."""
    items = list(usages)
    costs = [item.cost for item in items if item.cost is not None]
    models = {item.model for item in items if item.model}
    return TokenUsage(
        input_tokens=sum(item.input_tokens for item in items),
        output_tokens=sum(item.output_tokens for item in items),
        cached_input_tokens=sum(item.cached_input_tokens for item in items),
        reasoning_tokens=sum(item.reasoning_tokens for item in items),
        cost=sum(costs) if costs else None,
        model=models.pop() if len(models) == 1 else None,
        estimated=any(item.estimated for item in items),
    )


def total_usage(items: Sequence[tuple[TokenUsage, str]]) -> UsageTotals:
    """Total usages, each given with the category of its node."""
    per_model: dict[str, list[TokenUsage]] = {}
    per_category: dict[str, list[TokenUsage]] = {}
    for usage, category in items:
        per_model.setdefault(usage.model or "unknown", []).append(usage)
        per_category.setdefault(category, []).append(usage)
    return UsageTotals(
        total=sum_usage(usage for usage, _ in items),
        per_model={key: sum_usage(per_model[key]) for key in per_model},
        per_category={key: sum_usage(per_category[key]) for key in per_category},
    )


def context_size(messages: Sequence[Message]) -> int:
    """Return how many tokens a list of messages fills.

    This is the latest reported size plus the estimates of the messages after
    it, or the sum of the estimates when no size was reported.

    :param messages: Messages whose ``tokens`` are known.
    """
    size = 0
    for message in reversed(messages):
        if message.context_tokens is not None:
            return size + message.context_tokens
        size += message.tokens or 0
    return size


def tokens_by_category(messages: Sequence[Message]) -> dict[str, int]:
    """Return the estimated tokens of each category of message."""
    result: dict[str, int] = {}
    for message in messages:
        category = message.category or "generic"
        result[category] = result.get(category, 0) + (message.tokens or 0)
    return result
