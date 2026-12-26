"""Adding generated nodes to a graph body."""

from __future__ import annotations

# system imports
from collections.abc import Mapping

# local imports
from dotty.application.registry import Registry
from dotty.application.validation import check_edge
from dotty.domain.errors import NodeCookError
from dotty.domain.identity import is_node_name
from dotty.domain.models import (
    GRAPH_FILE,
    EdgeSpec,
    GraphBody,
    GraphPatch,
    NodeSpec,
    parse_port_ref,
)
from dotty.domain.node import Insertion, PortInfo
from dotty.domain.topology import ancestors, find_cycle


def _names_file(node: NodeSpec) -> bool:
    """Tell whether a node, or one inside it, has its graph in a file."""
    inside = node.body.nodes if node.body else ()
    return node.type == GRAPH_FILE or any(_names_file(item) for item in inside)


def _mark(node: NodeSpec, owner: str, registry: Registry) -> NodeSpec:
    """Return a generated node, marked and with its version."""
    if _names_file(node):
        raise NodeCookError(
            f"Generated node {node.name!r} cannot read a graph file: files are read "
            "before cooking."
        )
    node_type = registry.get(node.type, node.type_version)
    return node.model_copy(
        update={"generated_by": owner, "type_version": node_type.version}
    )


def _check_names(body: GraphBody, owner: str, nodes: list[NodeSpec]) -> None:
    taken = {node.name for node in body.nodes}
    for node in nodes:
        if not node.name.startswith(f"{owner}_") or not is_node_name(node.name):
            raise NodeCookError(
                f"Generated node {node.name!r} must be named "
                f"'{owner}_<role>', in snake_case."
            )
        if node.name in taken:
            raise NodeCookError(
                f"Generated node {node.name!r} has the name of another node. "
                "Rename the other one."
            )
        taken.add(node.name)


def _inherited_edges(
    body: GraphBody, nodes: list[NodeSpec], owner: str
) -> list[EdgeSpec]:
    """Copy the edges entering the inputs that new nodes inherit."""
    copies = []
    for node in nodes:
        if not node.inherits_from:
            continue
        origin = body.node(node.inherits_from)
        if origin is None:
            raise NodeCookError(
                f"{node.name!r} inherits from {node.inherits_from!r}, which "
                "is not in this graph."
            )
        for port in node.inherit_inputs:
            if port in node.inputs:
                continue
            copies += [
                EdgeSpec(
                    source=edge.source,
                    target=f"{node.name}.inputs.{port}",
                    generated_by=owner,
                )
                for edge in body.edges_to(origin.name, port)
            ]
    return copies


def _check(body: GraphBody, registry: Registry, edges: list[EdgeSpec]) -> None:
    for edge in edges:
        problem = check_edge(body, registry, edge)
        if problem:
            raise NodeCookError(
                f"Generated edge {edge.source} > {edge.target}: {problem}."
            )
    cycle = find_cycle(body)
    if cycle:
        raise NodeCookError(f"The generated nodes make a cycle: {' > '.join(cycle)}.")


def _patch_edges(
    body: GraphBody, owner: str, patch: GraphPatch, new: set[str]
) -> list[EdgeSpec]:
    """Return the edges of a patch, checking where they start and end."""
    allowed = new | {owner} | ancestors(body, {owner})
    edges = []
    for edge in patch.edges:
        try:
            source = parse_port_ref(edge.source)[0]
            target = parse_port_ref(edge.target)[0]
        except ValueError as error:
            raise NodeCookError(str(error)) from error
        if source not in allowed or target not in new:
            raise NodeCookError(
                f"Generated edge {edge.source} > {edge.target}: it must start "
                "from the generator, a node it needs or a generated node, and "
                "end at a generated node."
            )
        edges.append(
            EdgeSpec(source=edge.source, target=edge.target, generated_by=owner)
        )
    return edges


def _check_forwards(
    after: GraphBody,
    patch: GraphPatch,
    outputs: Mapping[str, PortInfo],
    new: set[str],
    registry: Registry,
) -> None:
    """Check that a generator only forwards outputs of its new nodes."""
    for port, target in patch.forwards.items():
        try:
            name, side, _ = parse_port_ref(target)
        except ValueError as error:
            raise NodeCookError(str(error)) from error
        if port not in outputs or name not in new or side != "outputs":
            raise NodeCookError(
                f"Forward {port} > {target}: it must go from an output of the "
                "generator to an output of a generated node."
            )
        probe = GraphBody(
            outputs={"value": {"type": outputs[port].type}}, nodes=after.nodes
        )
        _check(probe, registry, [EdgeSpec(source=target, target="graph.outputs.value")])


def apply_patch(
    body: GraphBody, owner: str, patch: GraphPatch, registry: Registry
) -> tuple[GraphBody, GraphPatch]:
    """Add the nodes of a generator to the graph that contains it.

    :param body: The graph.
    :param owner: Name of the generator.
    :param patch: What it returned.
    :param registry: Known node types.
    :returns: The new graph, and the patch as it was applied.
    :raises NodeCookError: If anything is wrong; nothing is applied then.
    """
    nodes = [_mark(node, owner, registry) for node in patch.nodes]
    _check_names(body, owner, nodes)
    new = {node.name for node in nodes}
    edges = _patch_edges(body, owner, patch, new)
    edges += _inherited_edges(body, nodes, owner)
    generator = body.node(owner)
    if generator is None:
        raise NodeCookError(f"There is no node {owner!r}.")
    node_type = registry.get(generator.type, generator.type_version)
    outputs = node_type.ports_of(generator)[1]
    after = body.model_copy(
        update={
            "nodes": tuple(
                (
                    node.model_copy(update={"forwards": patch.forwards})
                    if node.name == owner
                    else node
                )
                for node in (*body.nodes, *nodes)
            ),
            "edges": (*body.edges, *edges),
        }
    )
    _check_forwards(after, patch, outputs, new, registry)
    _check(after, registry, edges)
    return after, GraphPatch(
        nodes=tuple(nodes), edges=tuple(edges), forwards=patch.forwards
    )


def apply_insertion(
    body: GraphBody, owner: str, insertion: Insertion, registry: Registry
) -> tuple[GraphBody, GraphPatch]:
    """Put the node of a hook on the edge entering a port.

    :param body: The graph.
    :param owner: Name of the node whose hook asked for it.
    :param insertion: The new node and where it goes.
    :param registry: Known node types.
    :returns: The new graph, and what was added.
    :raises NodeCookError: If it is not possible.
    """
    node = _mark(insertion.node, owner, registry)
    _check_names(body, owner, [node])
    current = body.edges_to(owner, insertion.port)
    if len(current) != 1:
        raise NodeCookError(
            f"A hook can only insert a node on {insertion.port!r} if exactly "
            "one edge enters it."
        )
    edges = [
        EdgeSpec(
            source=current[0].source,
            target=f"{node.name}.inputs.{insertion.input_port}",
            generated_by=owner,
        ),
        *_inherited_edges(body, [node], owner),
        EdgeSpec(
            source=f"{node.name}.outputs.{insertion.output_port}",
            target=current[0].target,
            generated_by=owner,
        ),
    ]
    after = body.model_copy(
        update={
            "nodes": (*body.nodes, node),
            "edges": (
                *(
                    (
                        edge.model_copy(update={"replaced_by": node.name})
                        if edge is current[0]
                        else edge
                    )
                    for edge in body.edges
                ),
                *edges,
            ),
        }
    )
    _check(after, registry, edges)
    return after, GraphPatch(nodes=(node,), edges=tuple(edges))
