"""The ``context-usage`` node type."""

from __future__ import annotations

# third-party imports
from pydantic import BaseModel, Field

# local imports
from dotty.builtin.requests import with_tokens
from dotty.domain.errors import NodeCookError
from dotty.domain.messages import Message
from dotty.domain.node import CONTROL, CookContext, Node, NodeDefinition, register_node
from dotty.domain.services import ModelRef
from dotty.domain.usage import context_size, tokens_by_category


class ContextUsageInputs(BaseModel):
    """Inputs of the context-usage node."""

    messages: list[Message]
    model: str = Field(min_length=1)
    provider: str = "openrouter"
    window: int | None = Field(default=None, gt=0)


class ContextUsageOutputs(BaseModel):
    """Outputs of the context-usage node."""

    tokens: int
    window: int
    ratio: float
    by_category: dict[str, int]


async def find_window(
    context: CookContext, provider: str, model: str, window: int | None
) -> int:
    """Return the window that was set, else the one of the model.

    :raises NodeCookError: If neither is known.
    """
    if window is None:
        reference = ModelRef(provider=provider, model=model)
        window = await context.services.inference.context_window(reference)
    if window is None:
        raise NodeCookError(
            f"The context window of {model} is unknown. Set the window input."
        )
    return window


@register_node
class ContextUsage(Node[ContextUsageInputs, ContextUsageOutputs]):
    """Measure how full the window of a model is."""

    definition = NodeDefinition(
        name="context-usage",
        description="Measure how much messages fill the window of a model.",
        version="0.1.0",
        category=CONTROL,
    )

    async def cook(
        self, inputs: ContextUsageInputs, context: CookContext
    ) -> ContextUsageOutputs:
        """Measure the messages."""
        window = await find_window(
            context, inputs.provider, inputs.model, inputs.window
        )
        messages = await with_tokens(context.services, inputs.messages)
        size = context_size(messages)
        return ContextUsageOutputs(
            tokens=size,
            window=window,
            ratio=size / window,
            by_category=tokens_by_category(messages),
        )
