"""The ``merge-list`` node type."""

from __future__ import annotations

# system imports
from typing import Any

# third-party imports
from pydantic import BaseModel

# local imports
from dotty.domain.node import (
    CookContext,
    Node,
    NodeDefinition,
    port_field,
    register_node,
)


class MergeListInputs(BaseModel):
    """Inputs of the merge-list node."""

    lists: list[list[Any]] = port_field(multiple=True)
    flatten: bool = port_field(
        False, description="Replace items that are lists by their items."
    )


class MergeListOutputs(BaseModel):
    """Outputs of the merge-list node."""

    items: list[Any]


@register_node
class MergeList(Node[MergeListInputs, MergeListOutputs]):
    """Join lists."""

    definition = NodeDefinition(
        name="merge-list",
        description="Join lists into one, in the order of the edges.",
        version="0.1.0",
    )

    async def cook(
        self, inputs: MergeListInputs, context: CookContext
    ) -> MergeListOutputs:
        """Join the lists."""
        items = [item for part in inputs.lists for item in part]
        if inputs.flatten:
            groups = [i if isinstance(i, list) else [i] for i in items]
            items = [item for group in groups for item in group]
        return MergeListOutputs(items=items)
