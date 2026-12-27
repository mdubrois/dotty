"""The ``text-node`` node type."""

from __future__ import annotations

# third-party imports
from pydantic import BaseModel

# local imports
from dotty.domain.node import (
    INSTRUCTION,
    CookContext,
    Node,
    NodeDefinition,
    register_node,
)


class TextNodeInputs(BaseModel):
    """Inputs of the text node."""

    text: str


class TextNodeOutputs(BaseModel):
    """Outputs of the text node."""

    text: str


@register_node
class TextNode(Node[TextNodeInputs, TextNodeOutputs]):
    """Hold a text."""

    definition = NodeDefinition(
        name="text-node",
        description="Hold a text, such as an instruction.",
        version="0.1.0",
        category=INSTRUCTION,
    )

    async def cook(
        self, inputs: TextNodeInputs, context: CookContext
    ) -> TextNodeOutputs:
        """Return the text."""
        return TextNodeOutputs(text=inputs.text)
