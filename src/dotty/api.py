"""The Python interface of Dotty."""

from __future__ import annotations

# system imports
import asyncio
import json
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

# local imports
from dotty.adapters.outbound.cook_repository import FileCookRepository
from dotty.adapters.outbound.files import write_bytes
from dotty.application.conform_service import ConformMode
from dotty.application.cook_graph import CookGraph
from dotty.application.graph import Graph as _Graph
from dotty.application.graph_files import GraphFiles, load_spec
from dotty.application.ports.cipher import Cipher
from dotty.application.registry import Registry
from dotty.application.run import Run, RunRequest, RunResult
from dotty.application.run_service import RunService
from dotty.bootstrap import default_registry, make_registry, make_run_service
from dotty.domain.errors import GraphValidationError
from dotty.domain.models import ExecutionSpec
from dotty.domain.node import Node
from dotty.domain.services import DataCollection
from dotty.domain.versioning import ConformReport

_repository = FileCookRepository(sqlite=False, inline_limit=0)


class Graph(_Graph):
    """A graph under construction, using the installed libraries."""

    files = GraphFiles(_repository.read)

    def __init__(
        self,
        name: str,
        description: str,
        version: str,
        *,
        registry: Registry | None = None,
        context_options: Mapping[str, Any] | None = None,
        execution: ExecutionSpec | Mapping[str, Any] | None = None,
    ) -> None:
        """Create an empty graph.

        :param name: Name of the graph.
        :param description: What it does.
        :param version: Its semantic version.
        :param registry: Known node types; default those of the environment.
        :param context_options: Defaults of the options of the graph.
        :param execution: How and where its nodes run.
        """
        super().__init__(
            name,
            description,
            version,
            registry=registry or default_registry(),
            context_options=context_options,
            execution=execution,
        )

    @classmethod
    def from_json(cls, text: str, registry: Registry | None = None) -> _Graph:
        """Return the graph described by the text of a graph file.

        :raises GraphValidationError: With every problem at once.
        """
        registry = registry or default_registry()
        try:
            data = json.loads(text)
        except ValueError as error:
            raise GraphValidationError([f"graph: not valid JSON: {error}"]) from error
        if not isinstance(data, dict):
            raise GraphValidationError(["graph: not a JSON object"])
        return cls.from_spec(load_spec(data, registry, files=cls.files)[0], registry)


def load_graph(
    path: str | Path,
    *,
    conform: ConformMode = "exact",
    registry: Registry | None = None,
) -> tuple[_Graph, ConformReport]:
    """Read a graph file. The file is not modified.

    :param path: The file.
    :param conform: ``latest`` to upgrade every node to its latest version.
    :param registry: Known node types; default those of the environment.
    :returns: The graph, and what was upgraded.
    :raises GraphValidationError: With every problem at once.
    :raises ConformError: If something cannot be upgraded.
    """
    registry = registry or default_registry()
    path = Path(path)
    spec, report = load_spec(
        _repository.read(path), registry, conform, files=Graph.files, path=path
    )
    return Graph.from_spec(spec, registry), report


def save_graph(graph: _Graph, path: str | Path) -> None:
    """Write a graph file, atomically."""
    write_bytes(Path(path), graph.to_json().encode())


class Engine:
    """Cooks graphs."""

    def __init__(
        self,
        *,
        libraries: Sequence[str | Path] | None = None,
        node_types: Mapping[str, Sequence[type[Node]]] | None = None,
        store: str = "sqlite",
        service: RunService | None = None,
    ) -> None:
        """Create an engine.

        :param libraries: Library folders; default those listed in
            ``DOTTY_LIBRARY_PATH``.
        :param node_types: Node classes to add, by namespace.
        :param store: ``sqlite``, one database per cook graph, or
            ``filesystem``, many JSON files that any tool can read.
        :param service: Replaces everything above, in tests.
        """
        if service is None:
            registry = (
                default_registry()
                if libraries is None and not node_types
                else make_registry(libraries or (), node_types)
            )
            service = make_run_service(registry, store=store)
        self.service = service

    @property
    def registry(self) -> Registry:
        """The node types that this engine knows."""
        return self.service.registry

    def prepare(
        self,
        graph: _Graph | str | Path,
        *,
        inputs: Mapping[str, Any] | None = None,
        context_options: Mapping[str, Any] | None = None,
        cook_folder: str | Path | None = None,
        scheduler: str | None = None,
        max_parallel: int | None = None,
        data_collection: DataCollection | None = None,
        zdr: bool | None = None,
        cipher: Cipher | None = None,
    ) -> CookGraph:
        """Duplicate a design graph without cooking it.

        Cook the result several times to reuse its cache. The cook graph keeps the
        ``cipher``, if one is given. See ``start``.
        """
        return self.service.prepare(
            graph,
            RunRequest(
                inputs=inputs,
                context_options=context_options,
                cook_folder=cook_folder,
                scheduler=scheduler,
                max_parallel=max_parallel,
                data_collection=data_collection,
                zdr=zdr,
                cipher=cipher,
            ),
        )

    async def start(
        self,
        graph: _Graph | CookGraph | str | Path,
        *,
        inputs: Mapping[str, Any] | None = None,
        context_options: Mapping[str, Any] | None = None,
        cook_folder: str | Path | None = None,
        scheduler: str | None = None,
        max_parallel: int | None = None,
        target: str | None = None,
        from_node: str | None = None,
        recook: Iterable[str] = (),
        recook_downstream: bool = False,
        fail_fast: bool = False,
        data_collection: DataCollection | None = None,
        zdr: bool | None = None,
        cipher: Cipher | None = None,
    ) -> Run:
        """Start cooking.

        :param graph: A design graph, or a cook graph to resume.
        :param inputs: Inputs of the graph.
        :param context_options: Values of ``${CONTEXT_OPTIONS.name}``.
        :param cook_folder: Where to write the cook graph and its data.
        :param scheduler: Where every node runs.
        :param max_parallel: How many leaf nodes cook at once.
        :param target: Cook only this node and what it needs.
        :param from_node: Also cook everything after this node.
        :param recook: Nodes whose cached result is ignored.
        :param recook_downstream: Also recook what comes after them.
        :param fail_fast: Stop at the first failure.
        :param data_collection: ``deny`` to use only providers that do not collect
            the data. Applies to every model request, whatever the nodes ask.
        :param zdr: Whether to use only providers that keep nothing (zero data
            retention). Applies like ``data_collection``.
        :param cipher: Encrypts all that this cook writes, for example an
            ``AesGcmCipher``. Resuming the cook file needs the same one.
        """
        return await self.service.start(
            graph,
            RunRequest(
                inputs=inputs,
                context_options=context_options,
                cook_folder=cook_folder,
                scheduler=scheduler,
                max_parallel=max_parallel,
                target=target,
                from_node=from_node,
                recook=tuple(recook),
                recook_downstream=recook_downstream,
                fail_fast=fail_fast,
                data_collection=data_collection,
                zdr=zdr,
                cipher=cipher,
            ),
        )

    async def cook(
        self, graph: _Graph | CookGraph | str | Path, **options: Any  # noqa: ANN401
    ) -> RunResult:
        """Cook and wait for the result. See ``start`` for the options."""
        run = await self.start(graph, **options)
        try:
            return await run.result()
        except asyncio.CancelledError:
            await run.cancel()
            raise

    def cook_sync(
        self, graph: _Graph | CookGraph | str | Path, **options: Any  # noqa: ANN401
    ) -> RunResult:
        """Cook from code that has no event loop. See ``start``."""
        return asyncio.run(self.cook(graph, **options))
