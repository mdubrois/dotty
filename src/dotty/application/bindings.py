"""Where the inputs of a node come from, and what they say of it."""

from __future__ import annotations

# system imports
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import TypeAlias

# local imports
from dotty.application.ports.environment import Environment
from dotty.application.registry import NodeType
from dotty.application.scope import Loader, Scope, Settled
from dotty.domain.dynamic_variables import secret_variable, substitute
from dotty.domain.errors import DynamicVariableError, NodeCookError
from dotty.domain.messages import Json, SideEffects
from dotty.domain.models import ExecutionSpec, NodeSpec
from dotty.domain.node import InputSource, PortInfo

BASE_ENV = ("PATH", "HOME", "LANG", "TMPDIR")


@dataclass(frozen=True)
class Binding:
    """Where the value of one input comes from.

    ``key`` is its part of the cook key, and ``recorded`` what goes in the
    cook record, or None when the default is used.
    """

    key: Json
    load: Loader = field(repr=False)
    recorded: Json = None
    literal: bool = False
    source: InputSource | None = None
    secret: bool = False


def effective_env(execution: ExecutionSpec, environment: Environment) -> dict[str, str]:
    """Return the variables that node code can see."""
    names = (*BASE_ENV, *(execution.inherit_env or ()))
    found = {name: environment.get(name) for name in names}
    env = {name: value for name, value in found.items() if value is not None}
    return {**env, **execution.env}


ReadEnv: TypeAlias = Callable[[str], str | None]


def _bind_edges(port: PortInfo, settled: list[Settled]) -> Binding:
    items = [item for item in settled if item.state == "value"]

    async def load() -> Json:
        values = [await item.load() for item in items if item.load]
        return values if port.multiple else values[0]

    references = [
        {"cook_id": i.cook_id, "port": i.port, "digest": i.digest} for i in items
    ]
    return Binding(
        key={"edges": [item.digest for item in items]},
        load=load,
        recorded=references if port.multiple else next(iter(references), None),
        source=items[0].source if items else None,
        secret=port.type == "secret",
    )


def _bind_secret(value: Json, read_env: ReadEnv, *, authored: bool) -> Binding:
    if not authored or secret_variable(value) is None:
        raise DynamicVariableError(
            "A secret must be one ${ENV_VAR.NAME} dynamic variable, "
            "written by the author of the graph."
        )

    async def load() -> Json:
        return substitute(value, {}, read_env)

    return Binding({"secret": value}, load, value, True, None, True)


def _bind_literal(
    port: PortInfo,
    value: Json,
    options: Mapping[str, Json],
    read_env: ReadEnv,
    *,
    authored: bool,
) -> Binding:
    if port.type == "secret" and value is not None:
        return _bind_secret(value, read_env, authored=authored)
    as_written = port.verbatim or not authored
    resolved = value if as_written else substitute(value, options, read_env)

    async def load() -> Json:
        return resolved

    return Binding({"value": resolved}, load, value, True)


def bind_inputs(
    scope: Scope,
    node: NodeSpec,
    ports: Mapping[str, PortInfo],
    edges: Mapping[str, list[Settled]],
    execution: ExecutionSpec,
    environment: Environment,
) -> dict[str, Binding]:
    """Find the value of every input: an edge, else a literal, else a default.

    An input of the body of a container may have none.

    :raises DynamicVariableError: If a dynamic variable is unknown.
    :raises NodeCookError: If a required input has no value.
    """

    def read_env(name: str) -> str | None:
        return execution.env.get(name, environment.get(name))

    options = scope.context_options
    bindings = {}
    for name, port in ports.items():
        if name in edges:
            bindings[name] = _bind_edges(port, edges[name])
            continue
        literal = scope.find_literal(node, name)
        if literal is not None:
            value, authored = literal
            bindings[name] = _bind_literal(
                port, value, options, read_env, authored=authored
            )
        elif not port.required:
            default = _bind_literal(
                port, port.default, options, read_env, authored=True
            )
            bindings[name] = replace(default, recorded=None, literal=False)
        elif node.body is None or name not in node.body.inputs:
            raise NodeCookError(f"Input {name!r} is required.")
        # Otherwise it stays without a value: a node of the body tells if it needs it.
    return bindings


async def side_effects_of(
    node_type: NodeType, bindings: Mapping[str, Binding]
) -> SideEffects:
    """Return what cooking a node can do, which may depend on the tool it calls."""
    definition = node_type.definition
    if not definition.side_effects_from_tool:
        return definition.side_effects
    call = await bindings["tool_call"].load()
    for tool in await bindings["tools"].load():
        if isinstance(tool, dict) and tool.get("name") == call.get("name"):
            return tool.get("side_effects", "unsafe")
    return "read_only"
