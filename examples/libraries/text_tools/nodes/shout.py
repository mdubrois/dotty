"""An example node type."""

# third-party imports
from pydantic import BaseModel

# local imports
from dotty import CookContext, Node, NodeDefinition, register_node


class ShoutInputs(BaseModel):
    """Inputs of the shout node."""

    text: str
    mark: str = "!"


class ShoutOutputs(BaseModel):
    """Outputs of the shout node."""

    text: str


@register_node
class Shout(Node[ShoutInputs, ShoutOutputs]):
    """Uppercase a text."""

    definition = NodeDefinition(
        name="shout",
        description="Uppercase a text and append a mark.",
        version="0.1.0",
        category="generic",
    )

    async def cook(self, inputs: ShoutInputs, context: CookContext) -> ShoutOutputs:
        """Cook the node.

        :param inputs: Validated input values.
        :param context: Services, logging and streaming for this cook.
        :returns: The uppercased text.
        """
        await context.log("shouting")
        return ShoutOutputs(text=inputs.text.upper() + inputs.mark)
