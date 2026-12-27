"""Uppercase a text, in two versions."""

# third-party imports
from pydantic import BaseModel

# local imports
from dotty import ConformNode, CookContext, Node, NodeDefinition, register_node


class ShoutInputs(BaseModel):
    text: str
    suffix: str = "!"


class ShoutOutputs(BaseModel):
    text: str


@register_node
class Shout(Node[ShoutInputs, ShoutOutputs]):
    definition = NodeDefinition(
        name="shout", description="Uppercase a text.", version="0.2.0"
    )

    async def cook(self, inputs: ShoutInputs, context: CookContext) -> ShoutOutputs:
        await context.log("shouting")
        return ShoutOutputs(text=inputs.text.upper() + inputs.suffix)


@Shout.conform_step(from_version="0.1.0", to_version="0.1.1")
def rename_mark(node: ConformNode) -> ConformNode:
    node.rename_input("mark", "suffix")
    return node


@Shout.conform_step(from_version="0.1.1", to_version="0.2.0")
def no_change(node: ConformNode) -> ConformNode:
    return node
