"""The ``agent-loop`` node type."""

from __future__ import annotations

# system imports
from typing import Any

# third-party imports
from pydantic import BaseModel, Field

# local imports
from dotty.builtin.nodes.inference import Inference, InferenceInputs
from dotty.domain.errors import NodeCookError
from dotty.domain.messages import Message
from dotty.domain.models import EdgeSpec, GraphBody, NodeSpec, PortSpec
from dotty.domain.node import (
    REASONING,
    IterativeComposite,
    NodeDefinition,
    model_ports,
    register_node,
)
from dotty.domain.usage import TokenUsage
from dotty.domain.versioning import ConformNode

VERSION = "0.1.0"
"""Version of the nodes that call the tools."""


class AgentLoopInputs(InferenceInputs):
    """Inputs of the agent-loop node."""

    max_steps: int = Field(default=50, ge=1)


class AgentLoopOutputs(BaseModel):
    """Outputs of the agent-loop node."""

    text: str
    messages: list[Message]
    steps: int
    usage: TokenUsage


def _edge(source: str, target: str) -> EdgeSpec:
    return EdgeSpec(source=source, target=target)


def _tools_node(calls: list[dict[str, Any]]) -> NodeSpec:
    """Return the ``for-each`` that calls every pending tool."""
    return NodeSpec(
        name="tools",
        type="builtin:for-each",
        type_version=VERSION,
        inputs={"items": calls},
        body=GraphBody(
            inputs={
                "item": PortSpec(type="tool_call"),
                "tools": PortSpec(type="list[tool_spec]"),
            },
            outputs={"messages": PortSpec(type="list[message]")},
            nodes=(
                NodeSpec(
                    name="call", type="builtin:tool-execution", type_version=VERSION
                ),
            ),
            edges=(
                _edge("graph.inputs.item", "call.inputs.tool_call"),
                _edge("graph.inputs.tools", "call.inputs.tools"),
                _edge("call.outputs.messages", "graph.outputs.messages"),
            ),
        ),
    )


def _tool_step(
    calls: list[dict[str, Any]], history: str
) -> tuple[list[NodeSpec], list[EdgeSpec]]:
    """Return what calls the tools, then adds their results to the history."""
    nodes = [
        _tools_node(calls),
        NodeSpec(
            name="append",
            type="builtin:merge-list",
            type_version=VERSION,
            inputs={"flatten": True},
        ),
    ]
    edges = [
        _edge("graph.inputs.tools", "tools.inputs.tools"),
        _edge(history, "append.inputs.lists"),
        _edge("tools.outputs.messages", "append.inputs.lists"),
    ]
    return nodes, edges


@register_node
class AgentLoop(IterativeComposite[AgentLoopInputs, AgentLoopOutputs]):
    """Call a model and its tools until it stops asking for them."""

    definition = NodeDefinition(
        name="agent-loop",
        description="Call a model and its tools until it has its answer.",
        version="0.2.0",
        category=REASONING,
        consumes_tokens=True,
    )

    def next_iteration(
        self, inputs: dict[str, Any], index: int, previous: dict[str, Any] | None
    ) -> GraphBody | None:
        """Build a model call, after the tools the last one asked for.

        :param inputs: Input values of the loop.
        :param index: Number of the iteration.
        :param previous: Outputs of the last iteration.
        :raises NodeCookError: If ``max_steps`` is reached.
        """
        history = (previous or inputs)["messages"]
        calls = history[-1].get("tool_calls", []) if history else []
        if previous is not None and not calls:
            return None
        if index >= inputs["max_steps"]:
            raise NodeCookError(
                f"The model still asks for tools after {index} steps. Raise "
                "max_steps and resume the cook graph to continue."
            )
        ports = model_ports(Inference.inputs_model)
        first = index == 0
        passed = [
            name
            for name in ports
            if name != "messages" and (first or name not in ("prompt", "system"))
        ]
        edges = [
            _edge(f"graph.inputs.{name}", f"inference.inputs.{name}") for name in passed
        ]
        nodes = [
            NodeSpec(
                name="inference",
                type="builtin:inference",
                type_version=Inference.definition.version,
            )
        ]
        source = "graph.inputs.messages"
        if calls:
            tool_nodes, tool_edges = _tool_step(calls, source)
            nodes += tool_nodes
            edges += tool_edges
            source = "append.outputs.items"
        edges += [
            _edge(source, "inference.inputs.messages"),
            _edge("inference.outputs.text", "graph.outputs.text"),
            _edge("inference.outputs.messages", "graph.outputs.messages"),
        ]
        return GraphBody(
            inputs={name: PortSpec(type=port.type) for name, port in ports.items()},
            outputs={
                "text": PortSpec(type="str"),
                "messages": PortSpec(type="list[message]"),
            },
            nodes=tuple(nodes),
            edges=tuple(edges),
        )

    def finish(
        self, previous: dict[str, Any], steps: int, usage: TokenUsage
    ) -> dict[str, Any]:
        """Return the last answer, and the usage of every iteration."""
        return {
            "text": previous["text"],
            "messages": previous["messages"],
            "steps": steps,
            "usage": usage.model_dump(mode="json"),
        }


@AgentLoop.conform_step(from_version="0.1.0", to_version="0.2.0")
def add_web_search(node: ConformNode) -> ConformNode:
    """Keep a node written before ``web_search`` from starting to search.

    :param node: The stored node.
    """
    node.inputs.setdefault("web_search", False)
    return node
