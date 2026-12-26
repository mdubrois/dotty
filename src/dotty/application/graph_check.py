"""Describes a graph that may be unfinished, for tools that edit graphs."""

from __future__ import annotations

# system imports
from pathlib import Path
from typing import Any

# third-party imports
from pydantic import BaseModel, ConfigDict, Field

# local imports
from dotty.application.graph_files import GraphFiles, parse_with_files
from dotty.application.registry import Registry
from dotty.application.validation import (
    check_edge,
    needed_inputs,
    needed_ports,
    validate_graph,
)
from dotty.domain.errors import (
    ConformError,
    GraphValidationError,
    NotFoundError,
    RegistrationError,
)
from dotty.domain.identity import join_path
from dotty.domain.models import GraphBody, dump_body, dump_graph
from dotty.domain.node import PortInfo, default_label


class _Model(BaseModel):
    """Base of the immutable models of this module."""

    model_config = ConfigDict(frozen=True)


class NodePorts(_Model):
    """The ports of a node."""

    inputs: dict[str, PortInfo]
    outputs: dict[str, PortInfo]


class RefusedEdge(_Model):
    """An edge that is not allowed. ``path`` is that of the graph it is in."""

    path: str
    source: str
    target: str
    problem: str


class GraphCheck(_Model):
    """What is known of a graph, even if it cannot cook yet.

    ``graph`` is its description, conformed, or None if it is malformed. ``files``
    has the graphs read from other files, by the path of their node. ``needed_inputs``
    has the inputs that must have a value, by the path of their graph.
    """

    graph: dict[str, Any] | None = None
    problems: list[str] = Field(default_factory=list)
    refused_edges: list[RefusedEdge] = Field(default_factory=list)
    ports: dict[str, NodePorts] = Field(default_factory=dict)
    files: dict[str, dict[str, Any]] = Field(default_factory=dict)
    needed_inputs: dict[str, list[str]] = Field(default_factory=dict)


def _needed(body: GraphBody, path: str, registry: Registry) -> dict[str, list[str]]:
    """Return the inputs that need a value, of a body and those inside it."""
    found = {path: sorted(needed_inputs(body, registry))}
    for node in body.nodes:
        if node.body is not None:
            found |= _needed(node.body, join_path(path, node.name), registry)
    return found


def _labelled(ports: dict[str, PortInfo]) -> dict[str, PortInfo]:
    """Return ports that all have a label."""
    return {
        name: port.model_copy(update={"label": port.label or default_label(name)})
        for name, port in ports.items()
    }


def _walk(
    body: GraphBody,
    path: str,
    registry: Registry,
    ports: dict[str, NodePorts],
    refused: list[RefusedEdge],
) -> None:
    """Collect the ports and the refused edges of a body, at any depth."""
    for edge in body.edges:
        problem = check_edge(body, registry, edge)
        if problem:
            refused.append(
                RefusedEdge(
                    path=path, source=edge.source, target=edge.target, problem=problem
                )
            )
    for node in body.nodes:
        node_path = join_path(path, node.name)
        try:
            node_type = registry.get(node.type, node.type_version)
            found = node_type.ports_of(node)
            needed = needed_ports(node, node_type, registry)
        except (NotFoundError, RegistrationError, ValueError):
            # validate_graph reports it, with the path of the node.
            continue
        ports[node_path] = NodePorts(
            inputs={
                name: port.model_copy(update={"required": name in needed})
                for name, port in _labelled(found[0]).items()
            },
            outputs=_labelled(found[1]),
        )
        if node.body is not None:
            _walk(node.body, node_path, registry, ports, refused)


def _find_files(body: GraphBody, path: str) -> dict[str, dict[str, Any]]:
    """Return the bodies read from files, outermost first."""
    found = {}
    for node in body.nodes:
        if node.body is None:
            continue
        node_path = join_path(path, node.name)
        if node.body.source:
            found[node_path] = dump_body(node.body)
        found |= _find_files(node.body, node_path)
    return found


def check_graph(
    data: dict[str, Any],
    registry: Registry,
    *,
    files: GraphFiles | None = None,
    path: Path | None = None,
) -> GraphCheck:
    """Return the problems and the ports of a graph. Nothing cooks.

    :param data: The JSON object of the graph. It is not modified.
    :param registry: Known node types.
    :param files: Reads the graph files that nodes name.
    :param path: File of the graph itself, if it has one.
    """
    try:
        spec, errors, _ = parse_with_files(data, registry, files=files, path=path)
    except GraphValidationError as error:
        return GraphCheck(problems=list(error.errors))
    except ConformError as error:
        return GraphCheck(problems=[str(error)])
    ports: dict[str, NodePorts] = {}
    refused: list[RefusedEdge] = []
    _walk(spec.body, "", registry, ports, refused)
    problems = errors + validate_graph(spec, registry)
    return GraphCheck(
        graph=dump_graph(spec),
        problems=problems,
        refused_edges=refused,
        ports=ports,
        files=_find_files(spec.body, ""),
        needed_inputs=_needed(spec.body, "", registry),
    )
