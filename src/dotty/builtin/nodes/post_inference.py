"""The ``post-inference`` node type."""

from __future__ import annotations

# system imports
import json
from typing import Any, Literal

# third-party imports
from pydantic import BaseModel, Field, ValidationError

# local imports
from dotty.builtin.nodes.inference import InferenceInputs
from dotty.domain.dynamic_variables import has_dynamic_variable
from dotty.domain.errors import NodeCookError
from dotty.domain.messages import InferenceResponse, Message
from dotty.domain.models import (
    EdgeSpec,
    ExecutionSpec,
    GraphBody,
    GraphPatch,
    HooksSpec,
    NodeSpec,
    parse_port_ref,
)
from dotty.domain.node import (
    REASONING,
    CookContext,
    GeneratorResult,
    Node,
    NodeDefinition,
    register_node,
)

NOT_INHERITED = frozenset({"prompt", "system", "messages"})


class PostInferenceInputs(BaseModel):
    """Inputs of the post-inference node."""

    response: InferenceResponse
    mode: Literal["tool-calls", "graph-spec"] = "tool-calls"
    max_steps: int = Field(default=50, ge=1)
    allowed_types: list[str] = Field(default_factory=list)


class PostInferenceOutputs(BaseModel):
    """Outputs of the post-inference node."""

    text: str
    messages: list[Message]


class _Generated(BaseModel):
    """The graph that a model may answer with."""

    model_config = {"extra": "forbid"}

    nodes: tuple[NodeSpec, ...]
    edges: tuple[EdgeSpec, ...] = ()
    outputs: dict[Literal["text", "messages"], str]


def _check_nodes(nodes: tuple[NodeSpec, ...], allowed: set[str], path: str) -> None:
    """Refuse what a model may not write, at any depth."""
    for node in nodes:
        place = f"{path}{node.name}"
        if node.type not in allowed:
            raise NodeCookError(
                f"The model used the node type {node.type!r} in {place}, "
                "which is not in allowed_types."
            )
        if node.type == "builtin:python-code" or node.ports is not None:
            raise NodeCookError(f"The model may not write code ({place}).")
        if node.hooks != HooksSpec() or node.execution != ExecutionSpec():
            raise NodeCookError(f"The model may not set hooks or execution ({place}).")
        if node.inherits_from or node.generated_by or node.forwards:
            raise NodeCookError(f"The model may not set these keys ({place}).")
        if node.body is not None:
            _check_nodes(node.body.nodes, allowed, f"{place}/")


@register_node
class PostInference(Node[PostInferenceInputs, PostInferenceOutputs]):
    """Create the nodes that follow the answer of a model."""

    generator = True
    definition = NodeDefinition(
        name="post-inference",
        description="Create the nodes that follow the answer of a model.",
        version="0.1.0",
        category=REASONING,
    )

    @classmethod
    def validate_in_graph(cls, node: NodeSpec, body: GraphBody) -> list[str]:
        """Check that the response comes from an inference beside the node."""
        if node.inputs.get("mode", "tool-calls") != "tool-calls":
            return []
        for edge in body.edges_to(node.name, "response"):
            try:
                name = parse_port_ref(edge.source)[0]
            except ValueError:
                return []
            source = body.node(name)
            if source is not None and source.type == "builtin:inference":
                return []
        return ["response must come directly from an inference node"]

    async def cook(
        self, inputs: PostInferenceInputs, context: CookContext
    ) -> GeneratorResult:
        """Return the patch that the answer asks for."""
        response = inputs.response
        outputs = PostInferenceOutputs(
            text=response.text, messages=list(response.messages)
        )
        own = context.node_path.rpartition("/")[2]
        if inputs.mode == "graph-spec":
            patch = self._from_text(response.text, own, inputs.allowed_types)
        elif response.tool_calls:
            source = context.sources["response"].path.rpartition("/")[2]
            patch = self._agent(source, own, inputs.max_steps)
        else:
            patch = GraphPatch()
        return GeneratorResult(outputs, patch)

    @staticmethod
    def _agent(source: str, own: str, max_steps: int) -> GraphPatch:
        """Continue the conversation with an agent loop."""
        name = f"{own}_agent"
        return GraphPatch(
            nodes=(
                NodeSpec(
                    name=name,
                    type="builtin:agent-loop",
                    inputs={"max_steps": max_steps},
                    inherits_from=source,
                    inherit_inputs=tuple(
                        port
                        for port in InferenceInputs.model_fields
                        if port not in NOT_INHERITED
                    ),
                ),
            ),
            edges=(
                EdgeSpec(
                    source=f"{source}.outputs.messages",
                    target=f"{name}.inputs.messages",
                ),
            ),
            forwards={
                "text": f"{name}.outputs.text",
                "messages": f"{name}.outputs.messages",
            },
        )

    @staticmethod
    def _from_text(text: str, own: str, allowed: list[str]) -> GraphPatch:
        """Read the graph that a model wrote."""
        try:
            data: Any = json.loads(text)
            if has_dynamic_variable(data):
                raise NodeCookError("The model may not write dynamic variables.")
            spec = _Generated.model_validate(data)
            _check_nodes(spec.nodes, set(allowed), "")
        except ValidationError as error:
            problems = error.errors(include_input=False, include_url=False)
            places = [".".join(map(str, p["loc"])) for p in problems]
            raise NodeCookError(
                "The model did not answer with a valid graph. Problems in: "
                f"{', '.join(places)}."
            ) from error
        except ValueError as error:
            raise NodeCookError(
                f"The model did not answer with JSON: {error}"
            ) from error
        names = {node.name for node in spec.nodes}

        def rename(reference: str) -> str:
            name, _, rest = reference.partition(".")
            return f"{own}_{name}.{rest}" if name in names else reference

        return GraphPatch(
            nodes=tuple(
                node.model_copy(update={"name": f"{own}_{node.name}"})
                for node in spec.nodes
            ),
            edges=tuple(
                EdgeSpec(source=rename(edge.source), target=rename(edge.target))
                for edge in spec.edges
            ),
            forwards={port: rename(target) for port, target in spec.outputs.items()},
        )
