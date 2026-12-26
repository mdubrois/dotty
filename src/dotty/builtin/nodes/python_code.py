"""The ``python-code`` node type."""

from __future__ import annotations

# third-party imports
from pydantic import BaseModel, ConfigDict

# local imports
from dotty.domain.node import (
    CookContext,
    Node,
    NodeDefinition,
    port_field,
    register_node,
)


class PythonCodeInputs(BaseModel):
    """Inputs of the python-code node. Each node adds its own."""

    model_config = ConfigDict(extra="allow")

    code: str = port_field(
        verbatim=True,
        description="Python that reads inputs['name'] and sets outputs['name']",
    )


class PythonCodeOutputs(BaseModel):
    """Outputs of the python-code node. Each node declares them."""

    model_config = ConfigDict(extra="allow")


@register_node
class PythonCode(Node[PythonCodeInputs, PythonCodeOutputs]):
    """Run the Python code written in the node, in a process of its own.

    The code is not called from here: the ``code`` runtime starts the program
    that imports it. Nothing tells what it does, so it is ``unsafe``.
    """

    definition = NodeDefinition(
        name="python-code",
        description="Run your Python code, with the inputs and outputs you define.",
        version="0.1.0",
        runtime="code",
        side_effects="unsafe",
        declares_ports=True,
    )

    async def cook(
        self, inputs: PythonCodeInputs, context: CookContext
    ) -> PythonCodeOutputs:
        """Refuse to run the code in the engine."""
        raise NotImplementedError("The code runtime cooks this node.")
