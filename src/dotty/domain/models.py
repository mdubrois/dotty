"""Descriptions of graphs, nodes, ports and edges, and their JSON form."""

from __future__ import annotations

# system imports
from typing import Any, Literal, TypeAlias

# third-party imports
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator

# local imports
from dotty.domain.identity import is_valid_uid
from dotty.domain.messages import Json

SCHEMA_VERSION = "1.2.0"
SCHEDULERS = ("in-process", "out-of-process", "distributed")
GRAPH_FILE = "builtin:graph-file"
"""Type of the nodes whose body is in another file."""
GRAPH_FILE_PORT = "file"
CachePolicy: TypeAlias = Literal["auto", "never"]
COLOR = r"^#[0-9a-f]{6}$"
"""A color of a node or a group, as ``#rrggbb``."""


class _Spec(BaseModel):
    """Base of every description: immutable and strict about its keys."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class PortSpec(_Spec):
    """A port of a graph, or of a node type in another language.

    ``label`` is its name for people. Without one, it comes from the name.
    """

    type: str
    label: str | None = Field(default=None, min_length=1)
    description: str | None = None
    default: Any = None
    multiple: bool = False

    @property
    def has_default(self) -> bool:
        """Whether a default was given, even if it is null."""
        return "default" in self.model_fields_set


class NodePortsSpec(_Spec):
    """The ports that a node declares itself, when its type lets it."""

    inputs: dict[str, PortSpec] = Field(default_factory=dict)
    outputs: dict[str, PortSpec] = Field(default_factory=dict)


class GroupSpec(_Spec):
    """Nodes of one graph shown together. It has no effect on cooking."""

    name: str = Field(min_length=1)
    description: str | None = None
    color: str | None = Field(default=None, pattern=COLOR)
    nodes: tuple[str, ...] = Field(min_length=1)


class EdgeSpec(_Spec):
    """A connection between two ports.

    The last two fields only appear in cook files: ``generated_by`` marks an
    edge added while cooking, and ``replaced_by`` an edge that an inserted
    node took over.
    """

    source: str
    target: str
    generated_by: str | None = None
    replaced_by: str | None = None


class HooksSpec(_Spec):
    """Hooks of a node, as ``module:function`` references."""

    pre_cook: tuple[str, ...] = ()
    post_cook: tuple[str, ...] = ()


class ExecutionSpec(_Spec):
    """How and where the code of a node runs."""

    scheduler: str | None = None
    env: dict[str, str] = Field(default_factory=dict)
    interpreters: dict[str, str] = Field(default_factory=dict)
    inherit_env: tuple[str, ...] | None = None
    working_dir: str | None = None
    timeout_seconds: float | None = Field(default=None, gt=0)

    def merged_into(self, parent: ExecutionSpec) -> ExecutionSpec:
        """Return the settings of a child inside its parent.

        :param parent: Settings of the parent, already merged.
        """

        def pick(name: str) -> Json:
            own = getattr(self, name)
            return getattr(parent, name) if own is None else own

        return ExecutionSpec(
            scheduler=pick("scheduler"),
            env={**parent.env, **self.env},
            interpreters={**parent.interpreters, **self.interpreters},
            inherit_env=pick("inherit_env"),
            working_dir=pick("working_dir"),
            timeout_seconds=pick("timeout_seconds"),
        )


class BodySource(_Spec):
    """The file that a body was read from, and the settings it has there."""

    path: str
    execution: ExecutionSpec = ExecutionSpec()


class GraphBody(_Spec):
    """The contents of a graph."""

    context_options: dict[str, Any] = Field(default_factory=dict)
    inputs: dict[str, PortSpec] = Field(default_factory=dict)
    outputs: dict[str, PortSpec] = Field(default_factory=dict)
    nodes: tuple[NodeSpec, ...] = ()
    edges: tuple[EdgeSpec, ...] = ()
    groups: tuple[GroupSpec, ...] = ()
    positions: dict[str, tuple[int, int]] = Field(default_factory=dict)
    _sequential: bool = PrivateAttr(default=False)
    _source: BodySource | None = PrivateAttr(default=None)

    @property
    def sequential(self) -> bool:
        """Whether nodes cook one by one. Only set by dynamic composites."""
        return self._sequential

    def one_by_one(self) -> GraphBody:
        """Return the same body, whose nodes cook one by one."""
        copy = self.model_copy()
        copy._sequential = True
        return copy

    @property
    def source(self) -> BodySource | None:
        """The file it was read from. A graph file then has only its path."""
        return self._source

    def with_source(self, source: BodySource | None) -> GraphBody:
        """Return the same body, read from a file, or part of its graph."""
        copy = self.model_copy()
        copy._source = source
        return copy

    def node(self, name: str) -> NodeSpec | None:
        """Return a node by name, or None."""
        return next((n for n in self.nodes if n.name == name), None)

    def edges_to(self, name: str, port: str) -> list[EdgeSpec]:
        """Return the active edges entering a port, in order."""
        target = f"{name}.inputs.{port}"
        return [
            edge
            for edge in self.edges
            if edge.target == target and not edge.replaced_by
        ]


class NodeSpec(_Spec):
    """A node inside a graph.

    The last four fields are only set on nodes generated while cooking.
    """

    name: str
    type: str
    type_version: str = ""
    description: str | None = None
    category: str | None = None
    color: str | None = Field(default=None, pattern=COLOR)
    ports: NodePortsSpec | None = None
    inputs: dict[str, Any] = Field(default_factory=dict)
    hooks: HooksSpec = HooksSpec()
    execution: ExecutionSpec = ExecutionSpec()
    cache_policy: CachePolicy | None = None
    body: GraphBody | None = None
    generated_by: str | None = None
    inherits_from: str | None = None
    inherit_inputs: tuple[str, ...] = ()
    forwards: dict[str, str] = Field(default_factory=dict)


class CookInfo(_Spec):
    """Where a cook graph comes from, and how to cook it again."""

    design_uid: str
    design_path: str | None = None
    design_version: str
    created_at: str
    inputs: dict[str, Any] = Field(default_factory=dict)
    context_options: dict[str, Any] = Field(default_factory=dict)
    scheduler: str | None = None
    max_parallel: int = Field(default=4, ge=1)
    data_collection: Literal["allow", "deny"] = "allow"
    zdr: bool = False


class GraphSpec(_Spec):
    """A complete graph file."""

    schema_version: str = SCHEMA_VERSION
    uid: str | None = None
    name: str
    description: str
    version: str
    context_options: dict[str, Any] = Field(default_factory=dict)
    execution: ExecutionSpec = ExecutionSpec()
    inputs: dict[str, PortSpec] = Field(default_factory=dict)
    outputs: dict[str, PortSpec] = Field(default_factory=dict)
    nodes: tuple[NodeSpec, ...] = ()
    edges: tuple[EdgeSpec, ...] = ()
    groups: tuple[GroupSpec, ...] = ()
    positions: dict[str, tuple[int, int]] = Field(default_factory=dict)
    cook: CookInfo | None = None

    @field_validator("uid")
    @classmethod
    def _check_uid(cls, value: str | None) -> str | None:
        if value is not None and not is_valid_uid(value):
            raise ValueError("uid must be a UUID; remove it to get a new one")
        return value

    @property
    def body(self) -> GraphBody:
        """The contents of the graph, without its header."""
        return GraphBody(
            context_options=self.context_options,
            inputs=self.inputs,
            outputs=self.outputs,
            nodes=self.nodes,
            edges=self.edges,
            groups=self.groups,
            positions=self.positions,
        )

    def with_body(self, body: GraphBody) -> GraphSpec:
        """Return the same graph with other contents."""
        return self.model_copy(
            update={
                "inputs": body.inputs,
                "outputs": body.outputs,
                "nodes": body.nodes,
                "edges": body.edges,
                "groups": body.groups,
                "positions": body.positions,
            }
        )


class GraphPatch(_Spec):
    """What a generator adds after itself in its parent graph."""

    nodes: tuple[NodeSpec, ...] = ()
    edges: tuple[EdgeSpec, ...] = ()
    forwards: dict[str, str] = Field(default_factory=dict)


GraphBody.model_rebuild()
NodeSpec.model_rebuild()


def _dump_execution(spec: ExecutionSpec, *, root: bool) -> dict[str, Json]:
    data = spec.model_dump(mode="json", exclude_defaults=True)
    if root:
        data = {
            **({"scheduler": spec.scheduler} if spec.scheduler else {}),
            "env": spec.env,
            "interpreters": spec.interpreters,
            **{k: v for k, v in data.items() if k not in ("scheduler",)},
        }
    return data


def _dump_ports(ports: dict[str, PortSpec]) -> dict[str, Json]:
    result = {}
    for name, port in ports.items():
        data = port.model_dump(mode="json", exclude_defaults=True)
        if port.has_default:
            data["default"] = port.default
        result[name] = data
    return result


def _dump_node_ports(ports: NodePortsSpec | None) -> dict[str, Json] | None:
    if ports is None or ports == NodePortsSpec():
        return None
    return {"inputs": _dump_ports(ports.inputs), "outputs": _dump_ports(ports.outputs)}


def _dump_groups(groups: tuple[GroupSpec, ...]) -> list[dict[str, Json]]:
    return [group.model_dump(mode="json", exclude_defaults=True) for group in groups]


def _dump_positions(positions: dict[str, tuple[int, int]]) -> dict[str, list[int]]:
    return {card: list(place) for card, place in positions.items()}


def _dump_node(node: NodeSpec) -> dict[str, Json]:
    hooks, execution = node.hooks, node.execution
    optional = {
        "description": node.description,
        "category": node.category,
        "color": node.color,
        "ports": _dump_node_ports(node.ports),
        "inputs": node.inputs or None,
        "hooks": hooks.model_dump(mode="json") if hooks != HooksSpec() else None,
        "execution": (
            _dump_execution(execution, root=False)
            if execution != ExecutionSpec()
            else None
        ),
        "cache_policy": None if node.cache_policy == "auto" else node.cache_policy,
        "body": (
            None if node.body is None or node.body.source else dump_body(node.body)
        ),
        "generated_by": node.generated_by or None,
        "inherits_from": node.inherits_from or None,
        "forwards": node.forwards or None,
        "inherit_inputs": list(node.inherit_inputs) or None,
    }
    return {
        "name": node.name,
        "type": node.type,
        "type_version": node.type_version,
        **{key: value for key, value in optional.items() if value is not None},
    }


def dump_body(body: GraphBody) -> dict[str, Json]:
    """Return the JSON form of the body of a container."""
    head = {"context_options": body.context_options} if body.context_options else {}
    return {
        **head,
        "inputs": _dump_ports(body.inputs),
        "outputs": _dump_ports(body.outputs),
        "nodes": [_dump_node(node) for node in body.nodes],
        "edges": [
            edge.model_dump(mode="json", exclude_defaults=True) for edge in body.edges
        ],
        **({"groups": _dump_groups(body.groups)} if body.groups else {}),
        **({"positions": _dump_positions(body.positions)} if body.positions else {}),
    }


def dump_patch(patch: GraphPatch) -> dict[str, Json]:
    """Return the JSON form of a patch."""
    return {
        "nodes": [_dump_node(node) for node in patch.nodes],
        "edges": [
            edge.model_dump(mode="json", exclude_defaults=True) for edge in patch.edges
        ],
        "forwards": patch.forwards,
    }


def dump_graph(spec: GraphSpec) -> dict[str, Json]:
    """Return the JSON form of a graph, with keys in a stable order."""
    data: dict[str, Json] = {"schema_version": spec.schema_version}
    if spec.uid:
        data["uid"] = spec.uid
    data |= {
        "name": spec.name,
        "description": spec.description,
        "version": spec.version,
        "context_options": spec.context_options,
        "execution": _dump_execution(spec.execution, root=True),
    }
    body = dump_body(spec.body)
    keys = ("inputs", "outputs", "nodes", "edges", "groups", "positions")
    data |= {key: body[key] for key in keys if key in body}
    if spec.cook is not None:
        data["cook"] = spec.cook.model_dump(mode="json")
    return data


def strip_generated(body: GraphBody) -> GraphBody:
    """Return a body as it was before anything was generated in it."""
    nodes = []
    for node in body.nodes:
        if node.generated_by:
            continue
        inner = strip_generated(node.body) if node.body else None
        nodes.append(
            node.model_copy(update={"body": inner, "forwards": {}})
            if inner is not None or node.forwards
            else node
        )
    edges = [
        edge.model_copy(update={"replaced_by": None})
        for edge in body.edges
        if not edge.generated_by
    ]
    groups = _without_generated(body)
    return body.model_copy(
        update={"nodes": tuple(nodes), "edges": tuple(edges), "groups": groups}
    )


def _without_generated(body: GraphBody) -> tuple[GroupSpec, ...]:
    """Return the groups without the generated nodes, and without empty groups."""
    generated = {node.name for node in body.nodes if node.generated_by}
    groups = []
    for group in body.groups:
        names = tuple(name for name in group.nodes if name not in generated)
        if names:
            groups.append(group.model_copy(update={"nodes": names}))
    return tuple(groups)


def parse_port_ref(reference: str) -> tuple[str, str, str]:
    """Split ``node.outputs.port`` into its three parts.

    :raises ValueError: If the reference is malformed.
    """
    parts = reference.split(".")
    if len(parts) != 3 or parts[1] not in ("inputs", "outputs") or not all(parts):
        raise ValueError(
            f"{reference!r} must be written 'node.inputs.port' or 'node.outputs.port'"
        )
    return parts[0], parts[1], parts[2]
