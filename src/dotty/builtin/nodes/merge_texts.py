"""The ``merge-texts`` node type."""

from __future__ import annotations

# third-party imports
from pydantic import BaseModel

# local imports
from dotty.domain.node import (
    CONTEXT,
    CookContext,
    Node,
    NodeDefinition,
    port_field,
    register_node,
)


class MergeTextsInputs(BaseModel):
    """Inputs of the merge-texts node."""

    texts: list[str] = port_field(multiple=True)
    separator: str = "\n\n"


class MergeTextsOutputs(BaseModel):
    """Outputs of the merge-texts node."""

    text: str


@register_node
class MergeTexts(Node[MergeTextsInputs, MergeTextsOutputs]):
    """Join texts."""

    definition = NodeDefinition(
        name="merge-texts",
        description="Join texts into one, in the order of the edges.",
        version="0.1.0",
        category=CONTEXT,
    )

    async def cook(
        self, inputs: MergeTextsInputs, context: CookContext
    ) -> MergeTextsOutputs:
        """Join the texts."""
        return MergeTextsOutputs(text=inputs.separator.join(inputs.texts))
