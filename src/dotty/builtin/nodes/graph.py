"""The ``graph`` node type."""

from __future__ import annotations

# third-party imports
from pydantic import BaseModel

# local imports
from dotty.domain.models import GraphBody
from dotty.domain.node import (
    CONTROL,
    ContainerNode,
    NodeDefinition,
    PortInfo,
    declared_port,
    register_node,
)


class NoPorts(BaseModel):
    """The ports come from the body."""


@register_node
class GraphNode(ContainerNode[NoPorts, NoPorts]):
    """Cook a graph as one node."""

    definition = NodeDefinition(
        name="graph",
        description="A graph inside a graph.",
        version="0.1.0",
        category=CONTROL,
    )

    @classmethod
    def ports(
        cls, body: GraphBody | None
    ) -> tuple[dict[str, PortInfo], dict[str, PortInfo]]:
        """Return the ports of the body."""
        if body is None:
            raise ValueError("a graph needs a body")
        return (
            {name: declared_port(port) for name, port in body.inputs.items()},
            {
                name: PortInfo(type=port.type, label=port.label)
                for name, port in body.outputs.items()
            },
        )
