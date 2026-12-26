"""The state of one graph body while it cooks."""

from __future__ import annotations

# system imports
import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

# local imports
from dotty.application.registry import Registry
from dotty.domain.errors import NodeCookError, NotFoundError
from dotty.domain.identity import child_uid, join_path
from dotty.domain.messages import Json
from dotty.domain.models import (
    EdgeSpec,
    ExecutionSpec,
    GraphBody,
    NodeSpec,
    parse_port_ref,
)
from dotty.domain.node import InputSource
from dotty.domain.topology import ancestors, descendants

Loader = Callable[[], Awaitable[Any]]


@dataclass(frozen=True)
class Settled:
    """The final state of a port.

    The value is loaded only when a node needs it. For a secret, ``secret``
    is its unresolved dynamic variable and ``digest`` depends only on that.
    ``unknown`` only happens when looking at a graph without cooking it.
    """

    state: Literal["value", "inactive", "failed", "unknown"]
    digest: str = ""
    load: Loader | None = field(default=None, repr=False)
    cook_id: str | None = None
    port: str | None = None
    source: InputSource | None = None
    secret: str | None = None
    recooked: bool = False


def settled_value(
    value: Json,
    digest: str,
    *,
    cook_id: str | None = None,
    port: str | None = None,
    source: InputSource | None = None,
    recooked: bool = False,
) -> Settled:
    """Return the state of a port whose value is in memory."""

    async def load() -> Json:
        return value

    return Settled(
        "value",
        digest,
        load,
        cook_id=cook_id,
        port=port,
        source=source,
        recooked=recooked,
    )


@dataclass(frozen=True)
class Selection:
    """The nodes to cook in a scope, and inside its containers."""

    names: frozenset[str]
    inner: Mapping[str, Selection] = field(default_factory=dict)


@dataclass
class Scope:
    """One graph body, its inputs, and the ports of its nodes.

    ``inputs`` lacks those without a value: the edges from them are ignored.
    ``authored`` tells whether literals were written by the author of the
    graph, so that their dynamic variables are resolved. ``authored_body`` is a body
    from the author inside a scope that was generated.
    """

    path: str
    uid: str
    body: GraphBody
    inputs: dict[str, Settled]
    execution: ExecutionSpec
    context_options: dict[str, Any]
    authored: bool = True
    authored_body: GraphBody | None = None
    static: bool = True
    recooked: bool = False
    selection: Selection | None = None
    owner: InputSource | None = None
    slots: dict[tuple[str, str], asyncio.Future[Settled]] = field(default_factory=dict)
    group: asyncio.TaskGroup | None = None

    def node(self, name: str) -> NodeSpec:
        """Return the current description of a node."""
        spec = self.body.node(name)
        if spec is None:
            raise NotFoundError(f"{self.path or 'graph'} has no node {name!r}")
        return spec

    def path_of(self, name: str) -> str:
        """Return the path of a node."""
        return join_path(self.path, name)

    def uid_of(self, name: str) -> str:
        """Return the uid of a node."""
        return child_uid(self.uid, name)

    def selects(self, node: NodeSpec) -> bool:
        """Tell whether a node must cook in this run."""
        return (
            self.selection is None
            or bool(node.generated_by)
            or node.name in self.selection.names
        )

    def is_authored(self, node: NodeSpec) -> bool:
        """Tell whether the literals of a node come from an author."""
        return self.authored and not node.generated_by

    def has_authored(self, body: GraphBody) -> bool:
        """Tell whether the nodes of a body are those of ``authored_body``."""
        authored = self.authored_body
        return authored is not None and body.nodes is authored.nodes

    def add_slots(self, name: str, ports: list[str]) -> None:
        """Create the output ports of a node, not settled yet."""
        loop = asyncio.get_running_loop()
        for port in ports:
            self.slots.setdefault((name, port), loop.create_future())

    def settle(self, name: str, port: str, value: Settled) -> None:
        """Settle an output port."""
        slot = self.slots[name, port]
        if not slot.done():
            slot.set_result(value)

    def forward(self, name: str, port: str, target: str) -> None:
        """Settle an output port when another one is."""
        source, _, source_port = parse_port_ref(target)

        def copy(done: asyncio.Future[Settled]) -> None:
            if not done.cancelled():
                self.settle(name, port, done.result())

        self.slots[source, source_port].add_done_callback(copy)

    def edges_to(self, name: str, port: str) -> list[EdgeSpec]:
        """Return the edges that bring a value to a port, in order."""
        return [
            edge
            for edge in self.body.edges_to(name, port)
            if self.has_source(edge.source)
        ]

    def has_source(self, reference: str) -> bool:
        """Tell whether the source of an edge is not an input without a value."""
        name, _, port = parse_port_ref(reference)
        return name != "graph" or port in self.inputs

    async def read(self, reference: str) -> Settled:
        """Wait for the source of an edge."""
        name, _, port = parse_port_ref(reference)
        if name == "graph":
            return self.inputs[port]
        return await self.slots[name, port]

    def find_literal(self, node: NodeSpec, port: str) -> tuple[Json, bool] | None:
        """Return the literal of an input, followed through inheritance.

        :returns: The value and whether an author wrote it, or None.
        """
        seen: set[str] = set()
        while port not in node.inputs:
            if not node.inherits_from or port not in node.inherit_inputs:
                return None
            if node.name in seen:
                raise NodeCookError(f"{self.path_of(node.name)}: inherits from itself")
            seen.add(node.name)
            node = self.node(node.inherits_from)
        return node.inputs[port], self.is_authored(node)


def select(
    body: GraphBody, registry: Registry, path: str, *, downstream: bool
) -> Selection:
    """Return what to cook for ``target`` or ``from_node``.

    :param body: Body of the graph.
    :param registry: Known node types.
    :param path: Path of the node.
    :param downstream: Also cook what comes after the node.
    :raises NotFoundError: If there is no such node.
    """
    name, _, rest = path.partition("/")
    node = body.node(name)
    if node is None:
        raise NotFoundError(
            f"There is no node {path!r}. Generated nodes and iterations "
            "cannot be targeted; use the node that creates them."
        )
    wanted = {name}
    after = descendants(body, {name}) if downstream else set()
    wanted |= after
    names = frozenset(wanted | ancestors(body, wanted))
    if not rest or (downstream and after):
        if rest:
            _check_inside(node, registry, rest)
        return Selection(names)
    return Selection(
        names, {name: _select_inside(node, registry, rest, downstream=downstream)}
    )


def _select_inside(
    node: NodeSpec, registry: Registry, rest: str, *, downstream: bool
) -> Selection:
    if node.body is None:
        raise NotFoundError(f"{node.name!r} has no node {rest!r} to target.")
    if node.type != "builtin:for-each":
        return select(node.body, registry, rest, downstream=downstream)
    index, _, inside = rest.partition("/")
    if not index.isdigit():
        raise NotFoundError(
            f"{node.name!r} is a loop: write {node.name}/<number>/{rest}."
        )
    if not inside:
        return Selection(frozenset({index}))
    inner = select(node.body, registry, inside, downstream=downstream)
    return Selection(frozenset({index}), {index: inner})


def _check_inside(node: NodeSpec, registry: Registry, rest: str) -> None:
    """Check that a path exists, when the whole container cooks anyway."""
    _select_inside(node, registry, rest, downstream=False)
