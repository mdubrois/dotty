"""The ``graph-file`` node type."""

from __future__ import annotations

# third-party imports
from pydantic import BaseModel, Field

# local imports
from dotty.domain.models import GRAPH_FILE_PORT, GraphBody, PortSpec
from dotty.domain.node import (
    CONTROL,
    ContainerNode,
    NodeDefinition,
    PortInfo,
    model_ports,
    register_node,
)


class GraphFileInputs(BaseModel):
    """The other inputs come from the graph in the file."""

    file: str = Field(
        title="Graph file",
        description="path of the JSON file, from the folder of this graph",
    )


class GraphFileOutputs(BaseModel):
    """The outputs come from the graph in the file."""


def _seen_from_outside(port: PortSpec) -> PortInfo:
    return PortInfo(
        type=port.type,
        label=port.label,
        required=not port.has_default,
        default=port.default,
        multiple=port.multiple,
        description=port.description,
    )


@register_node
class GraphFile(ContainerNode[GraphFileInputs, GraphFileOutputs]):
    """Cook the graph of another file as one node.

    The file is read when the graph is loaded, which gives the node its body.
    """

    definition = NodeDefinition(
        name="graph-file",
        description="Cook a graph saved in another JSON file.",
        version="0.1.0",
        category=CONTROL,
    )

    @classmethod
    def ports(
        cls, body: GraphBody | None
    ) -> tuple[dict[str, PortInfo], dict[str, PortInfo]]:
        """Return ``file`` and the ports of the graph, once it is read."""
        own = model_ports(cls.inputs_model)
        if body is None:
            return own, {}
        if GRAPH_FILE_PORT in body.inputs:
            raise ValueError(
                f"the graph of a graph-file cannot have an input {GRAPH_FILE_PORT!r}; "
                "rename it"
            )
        inputs = {name: _seen_from_outside(port) for name, port in body.inputs.items()}
        outputs = {
            name: PortInfo(type=port.type, label=port.label)
            for name, port in body.outputs.items()
        }
        return {**own, **inputs}, outputs
