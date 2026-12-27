"""Hooks of the built-in nodes."""

from __future__ import annotations

# local imports
from dotty.builtin.requests import PrivacyInputs, fixed_tokens, with_tokens
from dotty.domain.errors import ContextOverflowError, ProviderError
from dotty.domain.models import NodeSpec
from dotty.domain.node import HookContext
from dotty.domain.services import ModelRef
from dotty.domain.usage import context_size


async def _window(context: HookContext) -> int | None:
    """Return the window of the inference, or None after a warning."""
    inputs = context.inputs
    if inputs.window is not None:
        return inputs.window
    window = None
    reference = ModelRef(provider=inputs.provider, model=inputs.model)
    try:
        window = await context.services.inference.context_window(reference)
    except ProviderError as error:
        context.log(f"Cannot read the context window: {error}", "warning")
    if window is None:
        context.log(
            f"The context window of {inputs.model} is unknown, so its history "
            "is not compacted. Set the window input.",
            "warning",
        )
    return window


def _compaction(
    context: HookContext, ratio: float, window: int, fixed: int
) -> NodeSpec:
    """Return the node that compacts the history of the inference."""
    inputs = context.inputs
    own = {
        "compact_at": ratio,
        "compact_to": min(inputs.compact_to, ratio),
        "window": window,
        "extra_tokens": fixed,
    }
    if inputs.compact_categories is not None:
        own["categories"] = list(inputs.compact_categories)
    inherited = ["provider", "api_key", *PrivacyInputs.model_fields]
    if inputs.compact_model is None:
        inherited.append("model")
    else:
        own["model"] = inputs.compact_model
    return NodeSpec(
        name=f"{context.node.name}_compact",
        type="builtin:compact-context",
        inputs=own,
        inherits_from=context.node.name,
        inherit_inputs=tuple(inherited),
    )


async def auto_compact(context: HookContext) -> None:
    """Insert a ``compact-context`` before an inference that is too big.

    :param context: Context of the ``pre_cook`` hook of an inference.
    :raises ContextOverflowError: If the request cannot fit in the window.
    """
    inputs = context.inputs
    if not inputs.auto_compact:
        return
    window = await _window(context)
    if window is None:
        return
    history = await with_tokens(context.services, inputs.messages)
    fixed = await fixed_tokens(
        context.services,
        system=inputs.system,
        prompt=inputs.prompt,
        tools=inputs.tools,
        history=history,
    )
    size = context_size(history) + fixed
    limit = int(inputs.compact_at * window)
    if inputs.max_tokens is not None:
        limit = min(limit, window - inputs.max_tokens)
    if size <= limit:
        return
    connected = bool(context.graph.edges_to(context.node.name, "messages"))
    if context.may_insert and connected and history and fixed < limit:
        node = _compaction(context, limit / window, window, fixed)
        context.insert_before("messages", node)
        return
    if size > window:
        raise ContextOverflowError(
            f"The request needs about {size} tokens and the window of "
            f"{inputs.model} is {window}. Shorten the prompt or the tools."
        )
