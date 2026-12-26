"""Loading and calling hooks."""

from __future__ import annotations

# system imports
import asyncio
import importlib
import inspect
from collections.abc import Callable
from typing import Any

# local imports
from dotty.domain.errors import NodeCookError
from dotty.domain.node import HookContext


def load_function(reference: str) -> Callable[..., Any]:
    """Import a ``module:function`` reference.

    :raises NodeCookError: If it cannot be found.
    """
    module_name, _, name = reference.partition(":")
    try:
        target: Any = importlib.import_module(module_name)
        for part in name.split("."):
            target = getattr(target, part)
    except (ImportError, AttributeError) as error:
        raise NodeCookError(
            f"Cannot load {reference!r}: {error}. Check the name, and that "
            "the module can be imported."
        ) from error
    if not callable(target):
        raise NodeCookError(f"{reference!r} is not a function.")
    return target


async def call_hook(reference: str, context: HookContext) -> None:
    """Call a hook. A synchronous one runs in a worker thread."""
    hook = load_function(reference)
    if inspect.iscoroutinefunction(hook):
        await hook(context)
        return
    result = await asyncio.to_thread(hook, context)
    if inspect.isawaitable(result):
        await result
