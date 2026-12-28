"""The HTTP API and its page. There is no authentication: keep it on this computer."""

from __future__ import annotations

# system imports
import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from importlib import metadata
from pathlib import Path
from typing import Annotated, Any

# third-party imports
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

# local imports
from dotty.adapters.inbound.local_only import LocalOnly
from dotty.adapters.outbound.environment import OsEnvironment
from dotty.application.cook_graph import CookGraph, absolute_spec, include_files
from dotty.application.graph import Graph
from dotty.application.graph_check import GraphCheck, check_graph
from dotty.application.graph_files import load_spec
from dotty.application.past_runs import CookSummary, PastRun
from dotty.application.ports.environment import Environment
from dotty.application.registry import NodeType
from dotty.application.run import Run, RunRequest
from dotty.application.run_service import GRAPHS_VARIABLE, RunService
from dotty.bootstrap import default_registry, make_run_service
from dotty.domain.errors import CookLockedError, DottyError, NotFoundError
from dotty.domain.events import CookRecord, NodeStatus
from dotty.domain.messages import Message
from dotty.domain.models import GraphSpec, dump_graph
from dotty.domain.services import DataCollection
from dotty.domain.usage import UsageReport

KEPT_RUNS = 100
"""Finished runs kept in memory. Older ones are read from the cook folder."""
INLINE_VARIABLE = "DOTTY_ALLOW_INLINE_GRAPHS"
WEB_FOLDER = Path(__file__).parent / "web"
"""The files of the web page."""
MAX_FOLDERS = 5000
"""Folders where the server looks for the path of a graph."""


class StartRun(BaseModel):
    """Body of ``POST /runs``."""

    model_config = ConfigDict(extra="forbid")

    graph: str | dict[str, Any] | None = None
    graph_path: str | None = None
    """File of a graph sent inline, from which its relative paths start."""
    cook: str | None = None
    inputs: dict[str, Any] | None = None
    context_options: dict[str, Any] | None = None
    scheduler: str | None = None
    max_parallel: int | None = Field(default=None, ge=1)
    target: str | None = None
    from_node: str | None = None
    recook: list[str] = Field(default_factory=list)
    recook_downstream: bool = False
    data_collection: DataCollection | None = None
    zdr: bool | None = None


class CheckGraph(BaseModel):
    """Body of ``POST /graphs/check``."""

    model_config = ConfigDict(extra="forbid")

    graph: dict[str, Any]
    graph_path: str | None = None


class LocateGraph(BaseModel):
    """Body of ``POST /graphs/locate``."""

    model_config = ConfigDict(extra="forbid")

    name: str
    text: str


class GraphPlace(BaseModel):
    """Answer of ``POST /graphs/locate``."""

    path: str | None
    name: str | None
    """The path from the folder of the graphs, for the files that nodes name."""


class StartedRun(BaseModel):
    """Answer of ``POST /runs``."""

    run_id: str
    cook_uid: str


def _graph_file(name: str, environment: Environment) -> Path:
    """Return the file of a named graph.

    :raises HTTPException: If it is outside the graphs folder.
    """
    folder = environment.get(GRAPHS_VARIABLE)
    if not folder:
        raise HTTPException(
            503, f"Set {GRAPHS_VARIABLE} on the server to use graphs by name."
        )
    root = Path(folder).resolve()
    path = (root / name).resolve()
    if path.suffix != ".json":
        path = path.with_name(f"{path.name}.json")
    if not path.is_relative_to(root) or not path.is_file():
        raise HTTPException(404, f"There is no graph {name!r}.")
    return path


def _has_text(path: Path, text: str) -> bool:
    """Tell whether a file can be read and holds exactly a text."""
    try:
        return path.read_bytes().decode("utf-8-sig") == text
    except OSError, UnicodeDecodeError:
        return False


def _locate(folder: str, name: str, text: str) -> GraphPlace:
    """Return where the only file with a name and a text is, if it is certain."""
    unknown = GraphPlace(path=None, name=None)
    top = Path(folder).resolve()
    found: list[Path] = []
    for count, (root, folders, files) in enumerate(os.walk(top)):
        if count >= MAX_FOLDERS:
            return unknown
        folders[:] = [
            item for item in folders if item[0] != "." and item != "node_modules"
        ]
        if name in files and _has_text(Path(root, name), text):
            found.append(Path(root, name))
    if len(found) != 1:
        return unknown
    return GraphPlace(path=str(found[0]), name=str(found[0].relative_to(top)))


class _PageFiles(StaticFiles):
    """The files of the page, that a browser must check before reusing.

    Without this, it can run an old module next to a newer one after an update.
    """

    def file_response(self, *args: Any, **kwargs: Any) -> Response:  # noqa: ANN401
        """Return a file, or that it did not change."""
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


def _needs_body(item: NodeType) -> bool:
    """Tell whether nodes of a type must be given a graph."""
    if not item.is_container:
        return False
    try:
        item.ports(None)
    except ValueError:
        return True
    return False


def _describe(item: NodeType) -> dict[str, Any]:
    """Return a node type, with the schemas of its ports."""
    return {
        "type": item.type_id,
        "version": item.version,
        "description": item.definition.description,
        "category": item.definition.category,
        "container": item.is_container,
        "needs_body": _needs_body(item),
        "declares_ports": item.definition.declares_ports,
        "inputs": item.inputs_model.model_json_schema(),
        "outputs": item.outputs_model.model_json_schema(),
    }


def _design(body: StartRun, runs: RunService, environment: Environment) -> Graph | Path:
    """Return the design graph of a request, or the path of its file.

    :raises HTTPException: If it is not allowed.
    """
    if isinstance(body.graph, str):
        return _graph_file(body.graph, environment)
    _check_inline(environment, "Graphs can run programs, so they are not accepted")
    data = {key: value for key, value in body.graph.items() if key != "cook"}
    path = Path(body.graph_path) if body.graph_path else None
    spec, _ = load_spec(data, runs.registry, files=runs.graph_files, path=path)
    if path is not None:
        spec = spec.with_body(include_files(spec.body))
        spec = absolute_spec(spec, path.absolute().parent)
    return Graph.from_spec(spec, runs.registry)


def _check_inline(environment: Environment, reason: str) -> None:
    """Refuse what only the page needs, unless the server allows it.

    :raises HTTPException: If it does not.
    """
    if environment.get(INLINE_VARIABLE) != "1":
        raise HTTPException(403, f"{reason} without {INLINE_VARIABLE}=1 on the server.")


def _source(
    body: StartRun, runs: RunService, environment: Environment
) -> Graph | CookGraph | Path:
    """Return the graph to cook, or the path of its file.

    :raises HTTPException: If it is not given, or not allowed.
    """
    if body.graph is None and body.cook is None:
        raise HTTPException(422, "Give 'graph', 'cook' or both.")
    design = _design(body, runs, environment) if body.graph is not None else None
    if body.cook is None:
        return design
    path = runs.find_cook(body.cook)
    if design is None:
        return path
    cook_graph, folder = runs.open(path), None
    if isinstance(design, Path):
        folder, opened = design.parent, runs.open(design)
        if not isinstance(opened, GraphSpec):
            raise HTTPException(422, f"{body.graph!r} is a cook graph.")
        design = Graph.from_spec(opened, runs.registry)
    cook_graph.replace_design(design, folder)
    # The new design comes with its own arguments: none of the old ones stays.
    empty = {"inputs": {}, "context_options": {}, "scheduler": None}
    given = {name: empty[name] for name in empty if name in body.model_fields_set}
    cook_graph.update_info(**given)
    return cook_graph


async def _event_stream(run: Run | PastRun, after: int) -> AsyncIterator[str]:
    async for event in run.events(after=after):
        yield (
            f"id: {event.seq}\nevent: {event.type}\n"
            f"data: {event.model_dump_json()}\n\n"
        )


async def _on_error(request: Request, error: DottyError) -> JSONResponse:
    status = 422
    if isinstance(error, NotFoundError):
        status = 404
    elif isinstance(error, CookLockedError):
        status = 409
    return JSONResponse({"detail": str(error)}, status)


def _add_graph_routes(app: FastAPI, runs: RunService, environment: Environment) -> None:
    @app.get("/node-types")
    async def node_types() -> list[dict[str, Any]]:
        """List the node types, with the schemas of their ports."""
        return [
            {**_describe(item), "latest": item is runs.registry.get(item.type_id)}
            for item in runs.registry.all()
        ]

    @app.post("/graphs/check")
    async def check(body: CheckGraph) -> GraphCheck:
        """Return the problems and the ports of a graph, without cooking it."""
        # Checking tells what is in the files, so it needs the same permission.
        files = runs.graph_files if environment.get(INLINE_VARIABLE) == "1" else None
        path = Path(body.graph_path) if body.graph_path else None
        return await asyncio.to_thread(
            check_graph, body.graph, runs.registry, files=files, path=path
        )

    @app.post("/graphs/locate")
    async def locate(body: LocateGraph) -> GraphPlace:
        """Return the path of a graph file that the caller already holds."""
        folder = environment.get(GRAPHS_VARIABLE) or "."
        return await asyncio.to_thread(_locate, folder, body.name, body.text)


def _add_cook_routes(app: FastAPI, runs: RunService, environment: Environment) -> None:
    @app.get("/cooks")
    async def cooks() -> list[CookSummary]:
        """List the newest cook graphs, with their last run."""
        # Unlike a uid, which must be known, this shows the work of everyone.
        _check_inline(environment, "Cook graphs are not listed")
        return await asyncio.to_thread(runs.list_cooks)

    @app.get("/cooks/{cook_uid}")
    async def cook(cook_uid: str) -> CookSummary:
        """Return a cook graph, with its last run."""
        return await asyncio.to_thread(runs.describe_cook, cook_uid)

    @app.get("/cooks/{cook_uid}/graph")
    async def cook_graph(cook_uid: str) -> dict[str, Any]:
        """Return the description of a cook graph, with its generated nodes."""
        path = await asyncio.to_thread(runs.find_cook, cook_uid)
        opened = await asyncio.to_thread(runs.open, path)
        return dump_graph(opened.spec if isinstance(opened, CookGraph) else opened)


def _add_start_routes(app: FastAPI, runs: RunService, environment: Environment) -> None:
    @app.post("/runs", status_code=202)
    async def start(body: StartRun) -> StartedRun:
        """Start a run of a new cook graph, or of an existing one."""
        options = body.model_dump(exclude={"graph", "graph_path", "cook"}, mode="json")
        source = await asyncio.to_thread(_source, body, runs, environment)
        run = await runs.start(source, RunRequest(**options))
        return StartedRun(run_id=run.run_id, cook_uid=run.cook_graph.uid)


def _add_result_routes(app: FastAPI, runs: RunService) -> None:
    @app.get("/runs/{run_id}")
    async def run_status(run_id: str) -> dict[str, Any]:
        """Return the status, the timing and the outputs of a run."""
        record = (await runs.find(run_id)).status()
        return record.model_dump(mode="json", exclude={"nodes"})

    @app.get("/runs/{run_id}/nodes")
    async def nodes(run_id: str) -> list[NodeStatus]:
        """Return the status of every node."""
        record = (await runs.find(run_id)).status()
        return list(record.nodes.values())

    @app.get("/runs/{run_id}/nodes/{node:path}")
    async def node(run_id: str, node: str) -> NodeStatus:
        """Return the status of a node, given by path or uid."""
        return (await runs.find(run_id)).status(node)

    @app.get("/runs/{run_id}/usage")
    async def usage(run_id: str) -> UsageReport:
        """Return the token usage of a run."""
        return (await runs.find(run_id)).usage()

    @app.get("/runs/{run_id}/graph")
    async def graph(run_id: str) -> dict[str, Any]:
        """Return the graph, with its generated nodes."""
        return dump_graph((await runs.find(run_id)).graph.spec)

    @app.get("/runs/{run_id}/artifacts/{cook_id}")
    async def artifact(run_id: str, cook_id: str) -> CookRecord:
        """Return a cook record."""
        return await (await runs.find(run_id)).record(cook_id)

    @app.get("/runs/{run_id}/messages/{digest}")
    async def message(run_id: str, digest: str) -> Message:
        """Return a message that a cook record refers to."""
        return await (await runs.find(run_id)).message(digest)


def _add_live_routes(app: FastAPI, runs: RunService) -> None:
    @app.get("/runs/{run_id}/events")
    async def events(
        run_id: str, last_event_id: Annotated[str | None, Header()] = None
    ) -> StreamingResponse:
        """Stream the events of a run, from the start or after an id."""
        run = await runs.find(run_id)
        after = int(last_event_id) if (last_event_id or "").isdigit() else 0
        return StreamingResponse(
            _event_stream(run, after), media_type="text/event-stream"
        )

    @app.post("/runs/{run_id}/cancel")
    async def cancel(run_id: str) -> dict[str, str]:
        """Stop a run."""
        run = runs.get(run_id)
        await run.cancel()
        record = run.status()
        return {"status": record.status}


def _add_page(app: FastAPI) -> None:
    @app.get("/version")
    async def version() -> dict[str, str]:
        """Return the version of Dotty."""
        return {"version": metadata.version("dotty")}

    @app.get("/", include_in_schema=False)
    async def page() -> FileResponse:
        """Return the web page."""
        headers = {"Cache-Control": "no-cache"}
        return FileResponse(WEB_FOLDER / "index.html", headers=headers)

    app.mount("/web", _PageFiles(directory=WEB_FOLDER))


def create_app(
    service: RunService | None = None, environment: Environment | None = None
) -> FastAPI:
    """Return the application.

    :param service: Replaces the default service, in tests.
    :param environment: Replaces ``os.environ``, in tests.
    """
    runs = service or make_run_service(default_registry())
    runs.keep_finished = max(runs.keep_finished, KEPT_RUNS)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        await runs.close()

    app = FastAPI(title="Dotty", lifespan=lifespan)
    app.exception_handler(DottyError)(_on_error)
    variables = environment or OsEnvironment()
    app.add_middleware(LocalOnly, environment=variables)
    _add_graph_routes(app, runs, variables)
    _add_cook_routes(app, runs, variables)
    _add_start_routes(app, runs, variables)
    _add_result_routes(app, runs)
    _add_live_routes(app, runs)
    _add_page(app)
    return app
