"""Loads graphs, with the graph files that their ``graph-file`` nodes name."""

from __future__ import annotations

# system imports
from collections.abc import Callable
from pathlib import Path
from typing import Any

# local imports
from dotty.application.conform_service import ConformMode, parse_spec
from dotty.application.registry import Registry
from dotty.application.validation import validate_graph
from dotty.domain.dynamic_variables import has_dynamic_variable
from dotty.domain.errors import DottyError, GraphValidationError, NotFoundError
from dotty.domain.identity import join_path, new_uid
from dotty.domain.models import (
    GRAPH_FILE,
    GRAPH_FILE_PORT,
    BodySource,
    GraphBody,
    GraphSpec,
    NodeSpec,
)
from dotty.domain.versioning import ConformChange, ConformReport

ReadFile = Callable[[Path], dict[str, Any]]


class GraphFiles:
    """Reads the graph files that nodes name."""

    def __init__(self, read: ReadFile, root: str | Path = ".") -> None:
        """Create the reader.

        :param read: Returns the JSON object of a file.
        :param root: Folder of the paths that are not found next to their graph.
        """
        self.read = read
        self.root = Path(root)

    def find(self, name: str, folder: Path | None) -> tuple[Path, dict[str, Any]]:
        """Return a graph file and its JSON object.

        :param name: The path, as written in the node.
        :param folder: Folder of the graph that names it, if it has one.
        :raises NotFoundError: If it is in neither folder.
        """
        try:
            path = Path(name).expanduser()
            places = [(base / path).resolve() for base in (folder, self.root) if base]
        except (RuntimeError, ValueError) as error:
            # An unknown user after "~", or a null character.
            raise NotFoundError(f"{name!r} is not a usable path: {error}") from error
        for place in dict.fromkeys(places):
            try:
                return place, self.read(place)
            except NotFoundError:
                continue
        looked = " or ".join(str(place) for place in dict.fromkeys(places))
        raise NotFoundError(f"there is no graph file {looked}")


class _Filler:
    """Gives their body to the nodes that name a file, at any depth."""

    def __init__(
        self, registry: Registry, files: GraphFiles | None, conform: ConformMode
    ) -> None:
        self.registry = registry
        self.files = files
        self.conform = conform
        self.errors: list[str] = []
        self.changes: list[ConformChange] = []

    def body(
        self, body: GraphBody, path: str, folder: Path | None, opened: tuple[Path, ...]
    ) -> GraphBody:
        nodes = []
        for node in body.nodes:
            node_path = join_path(path, node.name)
            inner = node.body
            if node.type == GRAPH_FILE:
                inner = self._file(body, node, node_path, folder, opened)
            elif inner is not None:
                inner = self.body(inner, node_path, folder, opened)
            nodes.append(
                node if inner is node.body else node.model_copy(update={"body": inner})
            )
        return body.model_copy(update={"nodes": tuple(nodes)})

    def _file(
        self,
        body: GraphBody,
        node: NodeSpec,
        path: str,
        folder: Path | None,
        opened: tuple[Path, ...],
    ) -> GraphBody | None:
        """Return the graph in the file of a node, or None after an error."""
        name = node.inputs.get(GRAPH_FILE_PORT)
        fixed = isinstance(name, str) and not has_dynamic_variable(name)
        if body.edges_to(node.name, GRAPH_FILE_PORT) or (
            name is not None and not fixed
        ):
            self.errors.append(
                f"{path}: input {GRAPH_FILE_PORT!r} must be a path written in the "
                "node, without dynamic variables or edges, because it is read "
                "before cooking"
            )
            return None
        if not name:
            # The validation reports that it is required.
            return None
        if self.files is None:
            self.errors.append(f"{path}: graph files cannot be read here")
            return None
        try:
            place, data = self.files.find(name, folder)
            return self._load(place, data, path, opened)
        except GraphValidationError as error:
            self.errors += [f"{path}: in {name}: {item}" for item in error.errors]
        except (DottyError, OSError) as error:
            self.errors.append(f"{path}: {error}")
        return None

    def _load(
        self, place: Path, data: dict[str, Any], path: str, opened: tuple[Path, ...]
    ) -> GraphBody:
        if place in opened:
            chain = " > ".join(item.name for item in (*opened, place))
            raise GraphValidationError([f"graph files contain each other: {chain}"])
        if data.get("cook"):
            raise GraphValidationError(["it is a cook file; use its design graph"])
        spec, errors, changes = parse_spec(data, self.registry, self.conform)
        if errors:
            raise GraphValidationError(errors)
        self.changes += [
            item.model_copy(update={"node_path": join_path(path, item.node_path)})
            for item in changes
        ]
        inner = self.body(spec.body, path, place.parent, (*opened, place))
        return inner.with_source(BodySource(path=str(place), execution=spec.execution))


def parse_with_files(
    data: dict[str, Any],
    registry: Registry,
    conform: ConformMode = "exact",
    *,
    files: GraphFiles | None = None,
    path: Path | None = None,
) -> tuple[GraphSpec, list[str], list[ConformChange]]:
    """Do as ``parse_spec``, and read the files that nodes name.

    A cook file already contains these graphs, as they were when it was made.

    :param files: Reads the files. Without it, naming one is an error.
    :param path: File of the graph itself, if it has one.
    """
    spec, errors, changes = parse_spec(data, registry, conform)
    if spec.cook is not None:
        return spec, errors, changes
    filler = _Filler(registry, files, conform)
    opened = (path.resolve(),) if path else ()
    folder = opened[0].parent if opened else None
    body = filler.body(spec.body, "", folder, opened)
    return spec.with_body(body), errors + filler.errors, changes + filler.changes


def load_spec(
    data: dict[str, Any],
    registry: Registry,
    conform: ConformMode = "exact",
    *,
    files: GraphFiles | None = None,
    path: Path | None = None,
) -> tuple[GraphSpec, ConformReport]:
    """Turn the JSON object of a file into a valid graph.

    :param data: The JSON object. It is not modified.
    :param registry: Known node types.
    :param conform: ``latest`` to upgrade every node to the latest version.
    :param files: Reads the graph files that nodes name.
    :param path: File of the graph itself, if it has one.
    :returns: The graph, and what was upgraded.
    :raises GraphValidationError: With every problem at once.
    :raises ConformError: If something cannot be upgraded.
    """
    spec, errors, changes = parse_with_files(
        data, registry, conform, files=files, path=path
    )
    if spec.uid is None:
        spec = spec.model_copy(update={"uid": new_uid()})
    errors = errors + validate_graph(spec, registry)
    if errors:
        raise GraphValidationError(errors)
    return spec, ConformReport(changes=tuple(changes))


def fill_node(node: NodeSpec, registry: Registry, files: GraphFiles | None) -> NodeSpec:
    """Return a node with the graph of the file it names, if it names one.

    :raises GraphValidationError: If the file cannot be used.
    """
    if node.type != GRAPH_FILE:
        return node
    filler = _Filler(registry, files, "exact")
    [filled] = filler.body(GraphBody(nodes=(node,)), "", None, ()).nodes
    if filler.errors:
        raise GraphValidationError(filler.errors)
    return filled
