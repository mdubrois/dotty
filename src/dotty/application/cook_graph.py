"""Duplicates a design graph into a cook graph."""

from __future__ import annotations

# system imports
from collections.abc import Mapping
from datetime import UTC
from pathlib import Path
from typing import Any

# local imports
from dotty.application.graph import Graph, NodeHandle, to_json_value
from dotty.application.ports.artifact_store import CookData, CookRef, CookRepository
from dotty.application.ports.clock import Clock
from dotty.application.registry import Registry
from dotty.domain.errors import GraphValidationError
from dotty.domain.identity import join_path, new_uid
from dotty.domain.models import (
    GRAPH_FILE,
    GRAPH_FILE_PORT,
    CookInfo,
    ExecutionSpec,
    GraphBody,
    GraphSpec,
    dump_graph,
)
from dotty.domain.services import DataCollection


def _absolute(text: str, folder: Path) -> str:
    return str((folder / Path(text).expanduser()).absolute())


def absolute_execution(spec: ExecutionSpec, folder: Path) -> ExecutionSpec:
    """Make the paths of execution settings absolute.

    An interpreter given as a bare name is looked up in ``PATH`` instead.
    """
    return spec.model_copy(
        update={
            "interpreters": {
                runtime: _absolute(path, folder) if "/" in path else path
                for runtime, path in spec.interpreters.items()
            },
            "working_dir": (
                _absolute(spec.working_dir, folder) if spec.working_dir else None
            ),
        }
    )


def absolute_body(body: GraphBody, folder: Path) -> GraphBody:
    """Make the paths of every node of a body absolute."""
    nodes = tuple(
        node.model_copy(
            update={
                "execution": absolute_execution(node.execution, folder),
                "body": (absolute_body(node.body, folder) if node.body else None),
            }
        )
        for node in body.nodes
    )
    return body.model_copy(update={"nodes": nodes})


def absolute_spec(spec: GraphSpec, folder: Path) -> GraphSpec:
    """Make every path of a graph absolute, from a folder."""
    settings = absolute_execution(spec.execution, folder)
    return spec.with_body(absolute_body(spec.body, folder)).model_copy(
        update={"execution": settings}
    )


def include_files(body: GraphBody, path: str = "") -> GraphBody:
    """Make the graphs read from other files part of this one.

    A cook graph is then complete: changing a file does not change it.

    :param path: Path of the graph in the whole description.
    :raises GraphValidationError: If the file of a node was not read.
    """
    nodes = []
    for node in body.nodes:
        node_path = join_path(path, node.name)
        inner = node.body
        if node.type == GRAPH_FILE and inner is None:
            raise GraphValidationError([f"{node_path}: its graph file was not read"])
        if inner is None:
            nodes.append(node)
            continue
        changes: dict[str, Any] = {"body": include_files(inner, node_path)}
        source = inner.source
        if source is not None:
            folder = Path(source.path).parent
            settings = absolute_execution(source.execution, folder)
            changes = {
                "body": absolute_body(changes["body"], folder).with_source(None),
                "inputs": {**node.inputs, GRAPH_FILE_PORT: source.path},
                "execution": node.execution.merged_into(settings),
            }
        nodes.append(node.model_copy(update=changes))
    return body.model_copy(update={"nodes": tuple(nodes)})


class CookGraph:
    """A graph that is cooked, with its own uid, file and data."""

    def __init__(
        self,
        graph: Graph,
        ref: CookRef,
        repository: CookRepository,
        *,
        saved: GraphSpec | None = None,
        revision: int = 0,
        owner: str | None = None,
    ) -> None:
        """Create the handle of a cook graph.

        :param graph: The graph, which has a ``cook`` object.
        :param ref: Its file, or its uid in a database.
        :param repository: Where it is, with its data.
        :param saved: What the repository is known to hold.
        :param revision: The one that was read.
        :param owner: The one it was opened for, if any.
        """
        self.graph = graph
        self.ref = ref
        self.owner = owner
        self.repository = repository
        self.data: CookData = repository.open_data(ref, revision)
        self._saved = saved

    @property
    def path(self) -> Path | None:
        """Its file, or None if it is in a database."""
        return self.ref if isinstance(self.ref, Path) else None

    @property
    def uid(self) -> str:
        """Uid of the cook graph."""
        return self.graph.uid

    @property
    def spec(self) -> GraphSpec:
        """Description of the graph, with its ``cook`` object."""
        return self.graph.spec

    @property
    def info(self) -> CookInfo:
        """Where it comes from, and how it was cooked."""
        info = self.graph.spec.cook
        if info is None:
            raise GraphValidationError(["graph: this is not a cook graph"])
        return info

    def node(self, name: str) -> NodeHandle:
        """Return a node, to change its inputs between runs."""
        return self.graph.node(name)

    def replace_design(self, design: Graph, folder: Path | None = None) -> None:
        """Put another design in this cook graph, to go on from its results.

        Nodes that are the same in both keep their results. The others cook in the
        next run. Inputs are kept if the design still has them, with their type.

        :param design: The graph, for example with more nodes. It is not modified.
        :param folder: Where its relative paths start; default the working folder.
        :raises GraphValidationError: If it is itself a cook graph.
        :raises GraphLockedError: If a run is cooking this graph.
        """
        spec, before, info = design.spec, self.spec, self.info
        if spec.cook is not None:
            raise GraphValidationError(["graph: give a design graph, not a cook graph"])
        inputs = {
            name: value
            for name, value in info.inputs.items()
            if name in spec.inputs
            and name in before.inputs
            and spec.inputs[name].type == before.inputs[name].type
        }
        info = info.model_copy(
            update={"inputs": inputs, "design_version": spec.version}
        )
        complete = spec.with_body(include_files(spec.body))
        placed = absolute_spec(complete, (folder or Path()).absolute())
        self.graph.replace_spec(
            placed.model_copy(update={"uid": self.uid, "cook": info})
        )

    def update_info(self, **changes: Any) -> None:  # noqa: ANN401
        """Change the ``cook`` object."""
        info = self.info.model_copy(update=changes)
        spec = self.graph.spec.model_copy(update={"cook": info})
        self.graph.replace_spec(spec)

    def save(self) -> None:
        """Store the graph again, atomically, if it changed. A run locks it."""
        spec = self.graph.spec
        if spec != self._saved:
            self.data.artifacts.write_graph(dump_graph(spec))
            self._saved = spec


def create_cook_graph(
    spec: GraphSpec,
    *,
    registry: Registry,
    repository: CookRepository,
    clock: Clock,
    folder: Path,
    design_path: Path | None,
    inputs: Mapping[str, Any],
    context_options: Mapping[str, Any],
    scheduler: str | None,
    max_parallel: int,
    data_collection: DataCollection,
    zdr: bool,
    owner: str | None = None,
) -> CookGraph:
    """Duplicate a design graph and store the copy.

    :param spec: The design graph, already valid. It is not modified.
    :param folder: Cook folder.
    :param design_path: File of the design graph, if it has one.
    :param owner: The only one who can open it, or None for anyone.
    """
    base = (design_path.parent if design_path else Path()).absolute()
    now = clock.now()
    copy = absolute_spec(spec, base).model_copy(
        update={
            "uid": new_uid(),
            "cook": CookInfo(
                design_uid=spec.uid or "",
                design_path=(str(design_path.absolute()) if design_path else None),
                design_version=spec.version,
                created_at=now.astimezone(UTC).isoformat(),
                inputs=to_json_value(dict(inputs)),
                context_options=to_json_value(dict(context_options)),
                scheduler=scheduler,
                max_parallel=max_parallel,
                data_collection=data_collection,
                zdr=zdr,
            ),
        }
    )
    name = design_path.stem if design_path else spec.name
    ref = repository.create(
        dump_graph(copy), name=name, time=now, folder=folder, owner=owner
    )
    graph = Graph.from_spec(copy, registry)
    return CookGraph(graph, ref, repository, saved=copy, owner=owner)
