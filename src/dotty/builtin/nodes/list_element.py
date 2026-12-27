"""The ``list-element`` node type."""

from __future__ import annotations

# system imports
import re
from typing import Any

# third-party imports
from pydantic import BaseModel

# local imports
from dotty.domain.errors import NodeCookError
from dotty.domain.node import (
    CookContext,
    Node,
    NodeDefinition,
    port_field,
    register_node,
)

_NUMBER = r"\s*([+-]?\d+)?\s*"
_INDEX = re.compile(rf"{_NUMBER}(?:(:){_NUMBER}(?::{_NUMBER})?)?")


def parse_index(text: str) -> int | slice:
    """Return an index or a slice written as in Python, with or without ``[]``.

    :raises NodeCookError: If it is neither.
    """
    inner = text.strip()
    if inner.startswith("[") and inner.endswith("]"):
        inner = inner[1:-1]
    match = _INDEX.fullmatch(inner)
    if match is None or not inner.strip():
        raise NodeCookError(f"{text!r} is not an index. Write 0, -1, :1, 1:3 or ::2.")
    first, colon, *others = match.groups()
    if colon is None:
        return int(first)
    start, stop, step = (int(part) if part else None for part in (first, *others))
    if step == 0:
        raise NodeCookError("The step of a slice cannot be 0.")
    return slice(start, stop, step)


class ListElementInputs(BaseModel):
    """Inputs of the list-element node."""

    items: list[Any]
    index: str = port_field(
        "0", description="as in Python: 0, -1, or a slice such as :1"
    )


class ListElementOutputs(BaseModel):
    """Outputs of the list-element node."""

    element: Any


@register_node
class ListElement(Node[ListElementInputs, ListElementOutputs]):
    """Take a part of a list."""

    definition = NodeDefinition(
        name="list-element",
        description="Get an element of a list, or a slice such as [:1].",
        version="0.1.0",
    )

    async def cook(
        self, inputs: ListElementInputs, context: CookContext
    ) -> ListElementOutputs:
        """Return the element, or the list of a slice."""
        index = parse_index(inputs.index)
        try:
            return ListElementOutputs(element=inputs.items[index])
        except IndexError as error:
            raise NodeCookError(
                f"There is no element {index}: the list has {len(inputs.items)}."
            ) from error
