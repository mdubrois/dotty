"""Building graphs in Python."""

from __future__ import annotations

# system imports
import json
from collections.abc import Callable, Iterable, Mapping
from typing import Any, NoReturn

# third-party imports
from pydantic import BaseModel, ValidationError

# local imports
from dotty.application.graph_files import GraphFiles, fill_node
from dotty.application.registry import Registry
from dotty.application.validation import (
    check_edge,
    check_literal,
    describe_error,
    validate_graph,
)
from dotty.domain.cook_key import file_json
from dotty.domain.errors import (
    EdgeError,
    GraphLockedError,
    GraphValidationError,
    NotFoundError,
    SerializationError,
)
from dotty.domain.identity import child_uid, is_node_name, is_uid, new_uid
from dotty.domain.messages import Json
from dotty.domain.models import (
    GRAPH_FILE_PORT,
    EdgeSpec,
    ExecutionSpec,
    GraphBody,
    GraphSpec,
    HooksSpec,
    NodePortsSpec,
    NodeSpec,
    PortSpec,
    dump_graph,
)
from dotty.domain.port_types import type_name
from dotty.domain.topology import find_cycle

Hook = str | Callable[..., Any]


def to_json_value(value: Json) -> Json:
    """Return a literal in the form it has in a graph file.

    :raises SerializationError: If it cannot be written as JSON.
    """
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, Mapping):
        return {str(key): to_json_value(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [to_json_value(item) for item in value]
    try:
        json.dumps(value)
    except (TypeError, ValueError) as error:
        raise SerializationError(
            f"A {type(value).__name__} cannot be written in a graph file."
        ) from error
    return value


def hook_reference(hook: Hook) -> str:
    """Return the ``module:function`` reference of a hook.

    :raises SerializationError: For a lambda or a local function.
    """
    if isinstance(hook, str):
        return hook
    name = getattr(hook, "__qualname__", "")
    module = getattr(hook, "__module__", "")
    if not name or not module or "<" in name:
        raise SerializationError(
            f"{hook!r} cannot be written in a graph file. Define the hook at "
            "the top level of a module."
        )
    return f"{module}:{name}"


class Edge:
    """A connection that was just made."""

    def __init__(self, spec: EdgeSpec) -> None:
        """Create the handle of an edge."""
        self.source = spec.source
        self.target = spec.target

    def __bool__(self) -> bool:
        """Refuse chains such as ``a > b > c``."""
        raise TypeError(
            "An edge is not a condition. Write one connection per line: "
            "'a > b > c' is not allowed."
        )

    def __repr__(self) -> str:
        """Return the edge as text."""
        return f"Edge({self.source!r}, {self.target!r})"


class PortHandle:
    """A port that can be connected."""

    __hash__ = object.__hash__

    def __init__(self, graph: Graph, reference: str) -> None:
        """Create the handle of a port."""
        self.graph = graph
        self.reference = reference

    def __gt__(self, target: PortHandle) -> Edge:
        """Connect this port to another one."""
        if not isinstance(target, PortHandle):
            return NotImplemented
        return self.graph.connect(self, target)

    def __repr__(self) -> str:
        """Return the reference of the port."""
        return f"PortHandle({self.reference!r})"


class Ports:
    """The ports of one side of a node, as attributes."""

    def __init__(
        self, graph: Graph, node: str, kind: str, names: Iterable[str]
    ) -> None:
        """Create the handles."""
        self._handles = {
            name: PortHandle(graph, f"{node}.{kind}.{name}") for name in names
        }
        self._owner = f"{node}.{kind}"

    def __getattr__(self, name: str) -> PortHandle:
        """Return a port.

        :raises AttributeError: If there is no such port.
        """
        if name.startswith("__") or name not in self.__dict__["_handles"]:
            known = ", ".join(self.__dict__.get("_handles", {})) or "none"
            raise AttributeError(
                f"{self.__dict__.get('_owner')} has no port {name!r} ({known})"
            )
        return self._handles[name]

    def __getitem__(self, name: str) -> PortHandle:
        """Return a port by name."""
        return getattr(self, name)

    def __dir__(self) -> list[str]:
        """List the ports."""
        return list(self._handles)


class NodeHandle:
    """A node of a graph being built."""

    def __init__(self, graph: Graph, name: str) -> None:
        """Create the handle of a node."""
        self._graph = graph
        self.name = name

    @property
    def spec(self) -> NodeSpec:
        """The current description of the node."""
        return self._graph.node_spec(self.name)

    @property
    def uid(self) -> str:
        """Uid of the node."""
        return child_uid(self._graph.uid, self.name)

    @property
    def inputs(self) -> Ports:
        """The input ports."""
        return Ports(self._graph, self.name, "inputs", self._ports(0))

    @property
    def outputs(self) -> Ports:
        """The output ports."""
        return Ports(self._graph, self.name, "outputs", self._ports(1))

    def _ports(self, side: int) -> Iterable[str]:
        spec = self.spec
        node_type = self._graph.registry.get(spec.type, spec.type_version)
        return node_type.ports_of(spec)[side]

    def set_input(self, name: str, value: Json) -> None:
        """Change an input literal.

        :raises GraphValidationError: If the input or value is invalid.
        """
        spec = self.spec
        value = to_json_value(value)
        self._graph.check_input(spec, name, value)
        spec = spec.model_copy(update={"inputs": {**spec.inputs, name: value}})
        if name == GRAPH_FILE_PORT:
            spec = fill_node(spec, self._graph.registry, self._graph.files)
        self._graph.replace_node(spec)


class Graph:
    """A graph under construction. It is also a node of another graph."""

    files: GraphFiles | None = None
    """What reads the files of ``graph-file`` nodes. A cook graph has none."""

    def __init__(
        self,
        name: str,
        description: str,
        version: str,
        *,
        registry: Registry,
        context_options: Mapping[str, Any] | None = None,
        execution: ExecutionSpec | Mapping[str, Any] | None = None,
    ) -> None:
        """Create an empty graph.

        :param name: Name of the graph.
        :param description: What it does.
        :param version: Its semantic version.
        :param registry: Known node types.
        :param context_options: Defaults of the options of the graph.
        :param execution: How and where its nodes run.
        """
        self.registry = registry
        self._locked: str | None = None
        self._spec = GraphSpec(
            uid=new_uid(),
            name=name,
            description=description,
            version=version,
            context_options=to_json_value(dict(context_options or {})),
            execution=ExecutionSpec.model_validate(execution or {}),
        )

    @classmethod
    def from_spec(cls, spec: GraphSpec, registry: Registry) -> Graph:
        """Return a graph with a given description."""
        graph = cls.__new__(cls)
        graph.registry = registry
        graph._locked = None
        graph._spec = spec if spec.uid else spec.model_copy(update={"uid": new_uid()})
        return graph

    @property
    def spec(self) -> GraphSpec:
        """The description of the graph. It cannot be modified."""
        return self._spec

    @property
    def uid(self) -> str:
        """Uid of the graph."""
        return self._spec.uid or ""

    @property
    def name(self) -> str:
        """Name of the graph."""
        return self._spec.name

    @property
    def inputs(self) -> Ports:
        """The inputs of the graph, seen from inside."""
        return Ports(self, "graph", "inputs", self._spec.inputs)

    @property
    def outputs(self) -> Ports:
        """The outputs of the graph, seen from inside."""
        return Ports(self, "graph", "outputs", self._spec.outputs)

    @property
    def nodes(self) -> list[NodeHandle]:
        """The nodes, in the order they were added."""
        return [NodeHandle(self, node.name) for node in self._spec.nodes]

    @property
    def locked(self) -> bool:
        """Whether changes are refused."""
        return self._locked is not None

    def lock(self, reason: str) -> None:
        """Refuse any change until ``unlock`` is called."""
        self._locked = reason

    def unlock(self) -> None:
        """Allow changes again."""
        self._locked = None

    def replace_spec(self, spec: GraphSpec) -> None:
        """Replace the whole description.

        :raises GraphLockedError: If the graph cannot change now.
        """
        if self._locked:
            raise GraphLockedError(
                f"Graph {self.name!r} cannot be changed: {self._locked}."
            )
        self._spec = spec

    def _update(self, **changes: Json) -> None:
        self.replace_spec(self._spec.model_copy(update=changes))

    def _fail(self, path: str, problem: str) -> NoReturn:
        raise GraphValidationError([f"{path}: {problem}"])

    def add_input(
        self,
        name: str,
        annotation: Json,
        *,
        description: str | None = None,
        **options: Json,
    ) -> PortHandle:
        """Declare an input of the graph.

        :param name: Name of the port.
        :param annotation: A type, or a port type name.
        :param description: What it is for.
        :param options: ``default``, ``multiple`` and ``label``.
        """
        port = self._port(annotation, description, options)
        self._update(inputs={**self._spec.inputs, name: port})
        return self.inputs[name]

    def add_output(
        self,
        name: str,
        annotation: Json,
        *,
        description: str | None = None,
        **options: Json,
    ) -> PortHandle:
        """Declare an output of the graph. See ``add_input``."""
        port = self._port(annotation, description, options)
        self._update(outputs={**self._spec.outputs, name: port})
        return self.outputs[name]

    @staticmethod
    def _port(
        annotation: Json, description: str | None, options: dict[str, Json]
    ) -> PortSpec:
        kind = annotation if isinstance(annotation, str) else type_name(annotation)
        if description is not None:
            options = {"description": description, **options}
        try:
            return PortSpec(type=kind, **to_json_value(options))
        except ValidationError as error:
            raise GraphValidationError([describe_error(error)]) from error

    def add(
        self,
        node: str | Graph,
        *,
        name: str,
        inputs: Mapping[str, Any] | None = None,
        description: str | None = None,
        category: str | None = None,
        color: str | None = None,
        ports: NodePortsSpec | Mapping[str, Any] | None = None,
        pre_cook: Iterable[Hook] = (),
        post_cook: Iterable[Hook] = (),
        execution: ExecutionSpec | Mapping[str, Any] | None = None,
        cache_policy: str | None = None,
        body: Graph | GraphBody | None = None,
        type_version: str = "",
    ) -> NodeHandle:
        """Add a node.

        :param node: A node type id, or a graph to nest.
        :param name: Name of the node, unique in this graph.
        :param inputs: Literal input values.
        :param description: What this node does.
        :param category: Replaces the category of the type.
        :param color: How editors show it, as ``#rrggbb``.
        :param ports: ``inputs`` and ``outputs`` that the node declares, if
            its type lets it.
        :param pre_cook: Hooks to call before cooking.
        :param post_cook: Hooks to call after cooking.
        :param execution: How and where it runs.
        :param cache_policy: ``never`` to cook in every run.
        :param body: Contents of a ``builtin:for-each``.
        :param type_version: Version of the type; default the latest.
        :raises GraphValidationError: If the node is not valid.
        """
        if not is_node_name(name):
            self._fail(name, "a node name must be snake_case")
        if self._spec.body.node(name) is not None:
            self._fail(name, "another node has the same name")
        if isinstance(node, Graph):
            child = node.spec
            description = description or child.description
            execution = execution or child.execution
            body, node = child.body, "builtin:graph"
        elif isinstance(body, Graph):
            body = body.spec.body
        node_type = self.registry.get(node, type_version)
        try:
            spec = NodeSpec(
                name=name,
                type=node,
                type_version=node_type.version,
                description=description,
                category=category,
                color=color,
                ports=ports,
                hooks=HooksSpec(
                    pre_cook=tuple(hook_reference(h) for h in pre_cook),
                    post_cook=tuple(hook_reference(h) for h in post_cook),
                ),
                execution=ExecutionSpec.model_validate(execution or {}),
                cache_policy=cache_policy,
                body=body,
            )
        except ValidationError as error:
            self._fail(name, describe_error(error))
        values = {key: to_json_value(value) for key, value in (inputs or {}).items()}
        spec = fill_node(
            spec.model_copy(update={"inputs": values}), self.registry, self.files
        )
        for key, value in values.items():
            self.check_input(spec, key, value)
        self._update(nodes=(*self._spec.nodes, spec))
        return NodeHandle(self, name)

    def check_input(self, node: NodeSpec, name: str, value: Json) -> None:
        """Check a literal.

        :raises GraphValidationError: If the input or value is invalid.
        """
        node_type = self.registry.get(node.type, node.type_version)
        ports, _ = node_type.ports_of(node)
        if name not in ports:
            known = ", ".join(ports) or "none"
            self._fail(node.name, f"there is no input {name!r} ({known})")
        fixed = None if node_type.is_container else node_type
        problem = check_literal(ports[name], value, fixed, name)
        if problem:
            self._fail(node.name, f"input {name!r}: {problem}")

    def connect(self, source: PortHandle, target: PortHandle) -> Edge:
        """Connect a port to another.

        :raises EdgeError: If the edge is not allowed.
        """
        if source.graph is not self or target.graph is not self:
            raise EdgeError(
                f"{source.reference} > {target.reference}: both ports must be "
                "in the same graph. Cross levels through graph ports."
            )
        edge = EdgeSpec(source=source.reference, target=target.reference)
        body = self._spec.body
        problem = check_edge(body, self.registry, edge)
        after = body.model_copy(update={"edges": (*body.edges, edge)})
        if problem is None:
            entering = [e for e in after.edges if e.target == edge.target]
            if len(entering) > 1 and not self._accepts_many(edge.target):
                problem = "the target accepts one edge only"
            elif cycle := find_cycle(after):
                problem = f"this makes a cycle: {' > '.join(cycle)}"
        if problem is not None:
            raise EdgeError(f"{edge.source} > {edge.target}: {problem}.")
        self._update(edges=after.edges)
        return Edge(edge)

    def _accepts_many(self, reference: str) -> bool:
        name, _, port = reference.split(".")
        if name == "graph":
            return self._spec.outputs[port].multiple
        node = self.node_spec(name)
        node_type = self.registry.get(node.type, node.type_version)
        return node_type.ports_of(node)[0][port].multiple

    def node(self, name: str) -> NodeHandle:
        """Return a node by name or uid.

        :raises NotFoundError: If there is no such node.
        """
        if is_uid(name):
            for spec in self._spec.nodes:
                if child_uid(self.uid, spec.name) == name:
                    return NodeHandle(self, spec.name)
        self.node_spec(name)
        return NodeHandle(self, name)

    def node_spec(self, name: str) -> NodeSpec:
        """Return the description of a node.

        :raises NotFoundError: If there is no such node.
        """
        spec = self._spec.body.node(name)
        if spec is None:
            raise NotFoundError(f"Graph {self.name!r} has no node {name!r}.")
        return spec

    def replace_node(self, spec: NodeSpec) -> None:
        """Replace the description of a node that has the same name."""
        nodes = tuple(
            spec if node.name == spec.name else node for node in self._spec.nodes
        )
        self._update(nodes=nodes)

    def duplicate(self) -> Graph:
        """Return a copy with a new uid."""
        spec = self._spec.model_copy(deep=True, update={"uid": new_uid()})
        return Graph.from_spec(spec, self.registry)

    def validate(self) -> None:
        """Check the whole graph.

        :raises GraphValidationError: With every problem at once.
        """
        errors = validate_graph(self._spec, self.registry)
        if errors:
            raise GraphValidationError(errors)

    def to_json(self) -> str:
        """Return the graph as the text of a graph file."""
        return file_json(dump_graph(self._spec))
