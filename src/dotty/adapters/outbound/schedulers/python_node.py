"""Calling the code of a Python node, in any process."""

from __future__ import annotations

# system imports
import asyncio
import inspect
from typing import Any

# local imports
from dotty.application.ports.scheduler import CookOutcome
from dotty.domain.errors import NodeCookError
from dotty.domain.models import dump_patch
from dotty.domain.node import CookContext, GeneratorResult, Node


async def call_node(
    cls: type[Node], inputs: dict[str, Any], context: CookContext
) -> CookOutcome:
    """Cook a node of a class.

    :param cls: The node class.
    :param inputs: Input values, as JSON.
    :param context: What the node can use.
    :returns: Its outputs, as JSON.
    :raises NodeCookError: If it returned something else than its outputs.
    """
    node = cls()
    values = cls.inputs_model.model_validate(inputs)
    if inspect.iscoroutinefunction(node.cook):
        result = await node.cook(values, context)
    else:
        result = await asyncio.to_thread(node.cook, values, context)
        if inspect.isawaitable(result):
            result = await result
    patch = None
    if isinstance(result, GeneratorResult):
        if not cls.generator:
            raise NodeCookError(
                f"{cls.__name__} returned a patch; set generator = True."
            )
        patch = dump_patch(result.patch)
        result = result.outputs
    if not isinstance(result, cls.outputs_model):
        raise NodeCookError(
            f"{cls.__name__}.cook returned a {type(result).__name__} instead "
            f"of {cls.outputs_model.__name__}."
        )
    return CookOutcome(
        result.model_dump(mode="json"), tuple(sorted(context.inactive_outputs)), patch
    )
