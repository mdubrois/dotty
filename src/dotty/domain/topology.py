"""Graph algorithms. The only module that imports networkx."""

from __future__ import annotations

# system imports
from collections.abc import Iterable

# third-party imports
import networkx as nx

# local imports
from dotty.domain.models import EdgeSpec, GraphBody, parse_port_ref


def _build(names: Iterable[str], edges: Iterable[EdgeSpec]) -> nx.DiGraph:
    graph = nx.DiGraph()
    graph.add_nodes_from(names)
    for edge in edges:
        if edge.replaced_by:
            continue
        source = parse_port_ref(edge.source)[0]
        target = parse_port_ref(edge.target)[0]
        if source in graph and target in graph:
            graph.add_edge(source, target)
    return graph


def _of(body: GraphBody) -> nx.DiGraph:
    return _build((node.name for node in body.nodes), body.edges)


def find_cycle(body: GraphBody) -> list[str] | None:
    """Return the node names of a cycle, or None if there is none."""
    try:
        cycle = nx.find_cycle(_of(body))
    except nx.NetworkXNoCycle:
        return None
    return [edge[0] for edge in cycle] + [cycle[0][0]]


def ancestors(body: GraphBody, names: Iterable[str]) -> set[str]:
    """Return every node that some nodes need, without those nodes."""
    graph = _of(body)
    names = set(names)
    found = set().union(*(nx.ancestors(graph, name) for name in names))
    return found - names


def descendants(body: GraphBody, names: Iterable[str]) -> set[str]:
    """Return every node downstream of some nodes, without those nodes."""
    graph = _of(body)
    names = set(names)
    found = set().union(*(nx.descendants(graph, name) for name in names))
    return found - names


def topological_order(body: GraphBody) -> list[str]:
    """Return the node names, each one after those it needs."""
    return list(nx.lexicographical_topological_sort(_of(body)))
