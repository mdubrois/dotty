"""The ``for-each`` node type."""

from __future__ import annotations

# system imports
from typing import Any

# third-party imports
from pydantic import BaseModel

# local imports
from dotty.domain.models import EdgeSpec, GraphBody, NodeSpec, PortSpec
from dotty.domain.node import (
    CONTROL,
    DynamicComposite,
    NodeDefinition,
    PortInfo,
    register_node,
)

OWN_PORTS = ("item", "index")


class ForEachPorts(BaseModel):
    """The other ports come from the body."""


def _passed_on(body: GraphBody) -> dict[str, PortSpec]:
    """Return the inputs of the body that every iteration receives."""
    return {name: port for name, port in body.inputs.items() if name not in OWN_PORTS}


def _iteration(body: GraphBody) -> GraphBody:
    """Return the body of one iteration.

    The loop already gathered the values of several edges in a list, so each of its
    inputs takes one edge.
    """
    inputs = {
        name: port.model_copy(update={"multiple": False})
        for name, port in body.inputs.items()
    }
    return body.model_copy(update={"inputs": inputs})


@register_node
class ForEach(DynamicComposite[ForEachPorts, ForEachPorts]):
    """Cook a body once per element of a list."""

    definition = NodeDefinition(
        name="for-each",
        description="Cook a graph once per element of a list.",
        version="0.1.0",
        category=CONTROL,
    )

    @classmethod
    def ports(
        cls, body: GraphBody | None
    ) -> tuple[dict[str, PortInfo], dict[str, PortInfo]]:
        """Return ``items``, ``sequential`` and the ports of the body."""
        if body is None:
            raise ValueError("a for-each needs a body")
        clash = {"items", "sequential"} & body.inputs.keys()
        if clash:
            raise ValueError(
                f"the body of a for-each cannot have an input {clash.pop()!r}"
            )
        item = body.inputs.get("item", PortSpec(type="any"))
        inputs = {
            "items": PortInfo(type=f"list[{item.type}]", required=True),
            "sequential": PortInfo(type="bool", default=False),
        }
        for name, port in _passed_on(body).items():
            inputs[name] = PortInfo(
                type=port.type,
                label=port.label,
                required=not port.has_default,
                default=port.default,
                multiple=port.multiple,
                description=port.description,
            )
        outputs = {
            name: PortInfo(type=f"list[{port.type}]", label=port.label)
            for name, port in body.outputs.items()
        }
        return inputs, outputs

    def expand(self, inputs: dict[str, Any]) -> GraphBody:
        """Create one iteration per item.

        :param inputs: Input values, as JSON.
        """
        body = self.body
        if body is None:
            raise ValueError("a for-each needs a body")
        iteration = _iteration(body)
        nodes, edges = [], []
        for index, item in enumerate(inputs["items"]):
            own = {"item": item, "index": index}
            nodes.append(
                NodeSpec(
                    name=str(index),
                    type="builtin:graph",
                    type_version="0.1.0",
                    inputs={
                        name: value
                        for name, value in own.items()
                        if name in body.inputs
                    },
                    body=iteration,
                )
            )
            edges += [
                EdgeSpec(source=f"graph.inputs.{name}", target=f"{index}.inputs.{name}")
                for name in _passed_on(body)
            ]
            edges += [
                EdgeSpec(
                    source=f"{index}.outputs.{name}", target=f"graph.outputs.{name}"
                )
                for name in body.outputs
            ]
        expanded = GraphBody(
            inputs=_passed_on(body),
            outputs={
                name: PortSpec(type=f"list[{port.type}]", multiple=True)
                for name, port in body.outputs.items()
            },
            nodes=tuple(nodes),
            edges=tuple(edges),
        )
        return expanded.one_by_one() if inputs["sequential"] else expanded
