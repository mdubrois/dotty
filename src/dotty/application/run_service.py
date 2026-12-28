"""Prepares, starts and finds runs."""

from __future__ import annotations

# system imports
import asyncio
import contextlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any, TypeAlias
from uuid import UUID

# third-party imports
from pydantic import ValidationError

# local imports
from dotty.application.cook_graph import CookGraph, create_cook_graph, include_files
from dotty.application.graph import Graph, to_json_value
from dotty.application.graph_files import GraphFiles, load_spec
from dotty.application.past_runs import CookSummary, PastRun
from dotty.application.ports.adapters import Adapters
from dotty.application.ports.artifact_store import (
    ArtifactStore,
    CookRef,
    CookRepository,
    no_cook,
)
from dotty.application.ports.cipher import Cipher
from dotty.application.registry import Registry
from dotty.application.run import Run, RunRequest
from dotty.application.scope import select
from dotty.application.validation import (
    adapter_of,
    check_schedulers,
    describe_error,
    needed_inputs,
    validate_graph,
)
from dotty.domain.errors import (
    CookLockedError,
    DottyError,
    EncryptionError,
    GraphValidationError,
    NotFoundError,
)
from dotty.domain.identity import is_uid
from dotty.domain.models import CookInfo, GraphSpec, strip_generated

Source: TypeAlias = Graph | CookGraph | str | Path | UUID
"""A graph, the path of its file, or the uid of a cook graph."""
DEFAULT_COOK_FOLDER = "./.dotty/cooks"
COOK_FOLDER_VARIABLE = "DOTTY_COOK_FOLDER"
GRAPHS_VARIABLE = "DOTTY_GRAPHS_DIR"
LISTED_COOKS = 50
"""Cook graphs that a list shows, the newest first."""
KEPT_PAST_RUNS = 20
"""Runs read from the disk that are kept, since a client asks for their parts."""


class RunService:
    """The one way to cook, whatever the interface."""

    def __init__(self, registry: Registry, adapters: Adapters) -> None:
        """Create the service.

        :param registry: Known node types.
        :param adapters: The outside world.
        """
        self.registry = registry
        self.adapters = adapters
        self.runs: dict[str, Run] = {}
        """Runs that are cooking, and the last finished ones if they are kept."""
        self.keep_finished = 0
        """How many finished runs ``get`` can still return. They hold all their
        outputs, so by default only the caller keeps them."""
        self._past: dict[str, PastRun] = {}

    def cook_folder(self, argument: str | Path | None = None) -> Path:
        """Return the folder of cook graphs.

        :param argument: Used if given, before the environment.
        """
        found = self.adapters.environment.get(COOK_FOLDER_VARIABLE)
        return Path(argument or found or DEFAULT_COOK_FOLDER).expanduser()

    @property
    def graph_files(self) -> GraphFiles:
        """What reads the files named by ``graph-file`` nodes."""
        root = self.adapters.environment.get(GRAPHS_VARIABLE) or "."
        read = self.adapters.repository.read
        return GraphFiles(lambda path: read(path).graph, root)

    def _repository(self, cipher: Cipher | None) -> CookRepository:
        repository = self.adapters.repository
        return repository.with_cipher(cipher) if cipher else repository

    def _ref(self, source: str | Path | UUID, repository: CookRepository) -> CookRef:
        """Return where a graph is, given by path or by uid."""
        if isinstance(source, UUID) or (isinstance(source, str) and is_uid(source)):
            return repository.find(str(source), self.cook_folder())
        return Path(source)

    def open(
        self,
        source: str | Path | UUID,
        cipher: Cipher | None = None,
        owner: str | None = None,
    ) -> CookGraph | GraphSpec:
        """Read a design file or a cook graph.

        :param source: The file, or the uid of a cook graph.
        :param cipher: The one that the cook graph was written with, if any.
        :param owner: The one that the cook graph was made for, if any.
        :raises NotFoundError: If it does not exist, or has another owner.
        :raises GraphValidationError: If the graph is invalid.
        :raises EncryptionError: If the cipher is missing or wrong.
        """
        repository = self._repository(cipher)
        ref = self._ref(source, repository)
        path = ref if isinstance(ref, Path) else None
        # The owner of a new cook is not that of the design file it comes from.
        stored = repository.read(ref, owner=None if path else owner)
        spec, _ = load_spec(
            stored.graph, self.registry, files=self.graph_files, path=path
        )
        if spec.cook is None:
            return spec
        if path is not None and owner is not None:
            raise DottyError(f"{path} is a cook file, and files have no owner.")
        graph = Graph.from_spec(spec, self.registry)
        return CookGraph(graph, ref, repository, revision=stored.revision, owner=owner)

    def find_cook(self, uid: str) -> CookRef:
        """Return where the cook graph with a uid is.

        :raises NotFoundError: If there is none in the cook folder.
        """
        return self.adapters.repository.find(uid, self.cook_folder())

    def delete_cook(self, source: str | Path | UUID, owner: str | None = None) -> None:
        """Delete a cook graph and all its data. A run that uses it stops.

        :raises NotFoundError: If it does not exist, or has another owner.
        """
        repository = self.adapters.repository
        repository.delete(self._ref(source, repository), owner=owner)

    def delete_cooks(self, owner: str) -> int:
        """Delete every cook graph of an owner, and return how many there were."""
        return self.adapters.repository.delete_all(owner=owner)

    def _summary(self, ref: CookRef, data: dict[str, Any]) -> CookSummary:
        """Describe a cook graph and its last run."""
        found = CookSummary(
            cook_uid=data["uid"],
            name=str(data.get("name", "")),
            file=ref.name if isinstance(ref, Path) else None,
            path=str(ref.absolute()) if isinstance(ref, Path) else None,
            created_at=str(data["cook"].get("created_at", "")),
        )
        cooking = (run for run in list(self.runs.values()) if not run.done)
        last = next(
            (run.status() for run in cooking if run.cook_graph.uid == found.cook_uid),
            None,
        )
        if last is None:
            runs = self.adapters.repository.open_data(ref).artifacts.read_runs()
            last = runs[-1] if runs else None
        if last is None:
            return found
        return found.model_copy(
            update={
                "run_id": last.run_id,
                "started_at": last.started_at,
                "status": last.status,
            }
        )

    def list_cooks(self) -> list[CookSummary]:
        """Return the newest cook graphs of the cook folder, the newest first."""
        cooks = sorted(
            self.adapters.repository.list_cooks(self.cook_folder()),
            key=lambda item: str(item[1]["cook"].get("created_at", "")),
            reverse=True,
        )
        return [self._summary(*item) for item in cooks[:LISTED_COOKS]]

    def describe_cook(self, uid: str) -> CookSummary:
        """Return a cook graph of the cook folder, with its last run.

        :raises NotFoundError: If there is none with this uid.
        """
        ref = self.find_cook(uid)
        return self._summary(ref, self.adapters.repository.read(ref).graph)

    def prepare(
        self, source: Source, request: RunRequest, *, to_run: bool = False
    ) -> CookGraph:
        """Return the cook graph to use, creating it for a design graph.

        Arguments that are given replace those of an existing cook graph.

        :param source: A graph, a path, a cook graph or its uid.
        :param request: What was asked.
        :param to_run: Whether it is cooked now, so that nothing may miss.
        :raises GraphValidationError: If the graph or an input is invalid.
        :raises CookLockedError: If a run is using the cook graph.
        """
        design_path = Path(source) if isinstance(source, str | Path) else None
        opened = self._opened(source, request)
        existing = opened if isinstance(opened, CookGraph) else None
        if existing is not None:
            spec = existing.spec.with_body(strip_generated(existing.spec.body))
        else:
            spec = opened.with_body(include_files(opened.body))
        errors = validate_graph(spec, self.registry)
        if errors:
            raise GraphValidationError(errors)
        repository = (
            existing.repository if existing else self._repository(request.cipher)
        )
        settings = self._settings(
            spec,
            existing.info if existing else None,
            request,
            encrypted=repository.encrypted,
        )
        if to_run:
            self._check_complete(spec, settings["inputs"], request)
        if existing is not None:
            existing.update_info(**settings)
            return existing
        return create_cook_graph(
            spec,
            registry=self.registry,
            repository=repository,
            clock=self.adapters.clock,
            folder=self.cook_folder(request.cook_folder),
            design_path=design_path,
            owner=request.owner,
            **settings,
        )

    def _opened(self, source: Source, request: RunRequest) -> CookGraph | GraphSpec:
        """Return what a source holds, checking that it can be used."""
        opened: CookGraph | GraphSpec
        if isinstance(source, str | Path | UUID):
            opened = self.open(source, request.cipher, request.owner)
        elif isinstance(source, Graph):
            opened = source.spec
            if opened.cook is not None:
                raise GraphValidationError(
                    ["graph: pass the cook graph itself, its path or its uid"]
                )
        else:
            opened = source
            if request.owner not in (None, source.owner):
                raise no_cook(source.ref)
            if request.cipher is not None and not source.repository.encrypted:
                raise EncryptionError(
                    f"{source.ref} was prepared without a cipher. Give the cipher "
                    "to prepare()."
                )
        if isinstance(opened, CookGraph) and opened.graph.locked:
            raise CookLockedError(
                f"A run is already cooking {opened.ref}. Wait for it, or cancel it."
            )
        return opened

    def _settings(
        self,
        spec: GraphSpec,
        stored: CookInfo | None,
        request: RunRequest,
        *,
        encrypted: bool,
    ) -> dict[str, Any]:
        """Return the settings of a cook: the stored ones, then the new ones."""
        scheduler = request.scheduler or (stored.scheduler if stored else None)
        inputs = {
            **(stored.inputs if stored else {}),
            **self._check_inputs(spec, request),
        }
        check_schedulers(spec, scheduler, encrypted=encrypted)
        limit = request.max_parallel
        if limit is None:
            limit = stored.max_parallel if stored else 4
        if limit < 1:
            raise GraphValidationError(["graph: max_parallel must be 1 or more"])
        return {
            "inputs": inputs,
            "context_options": {
                **(stored.context_options if stored else {}),
                **to_json_value(dict(request.context_options or {})),
            },
            "scheduler": scheduler,
            "max_parallel": limit,
            "data_collection": request.data_collection
            or (stored.data_collection if stored else "allow"),
            "zdr": (
                request.zdr
                if request.zdr is not None
                else stored is not None and stored.zdr
            ),
        }

    def _check_complete(
        self, spec: GraphSpec, inputs: Mapping[str, Any], request: RunRequest
    ) -> None:
        """Check what can be before a cook file is written."""
        needed = needed_inputs(spec.body, self.registry)
        missing = [
            f"graph: input {name!r} is required"
            for name in spec.inputs
            if name in needed and name not in inputs
        ]
        if missing:
            raise GraphValidationError(missing)
        name = request.target or request.from_node
        if name and not is_uid(name):
            select(spec.body, self.registry, name, downstream=False)

    def _check_inputs(self, spec: GraphSpec, request: RunRequest) -> dict[str, Any]:
        """Convert and validate the inputs given to a run."""
        given = to_json_value(dict(request.inputs or {}))
        errors = []
        for name, text in (request.text_inputs or {}).items():
            port = spec.inputs.get(name)
            if port is None or port.type == "str":
                given[name] = text
                continue
            try:
                given[name] = json.loads(text)
            except ValueError:
                errors.append(f"graph: input {name!r} must be JSON")
        for name, value in given.items():
            if name not in spec.inputs:
                known = ", ".join(spec.inputs) or "none"
                errors.append(f"graph: there is no input {name!r} ({known})")
                continue
            adapter = adapter_of(spec.inputs[name].type)
            try:
                given[name] = adapter.dump_python(
                    adapter.validate_python(value), mode="json"
                )
            except ValidationError as error:
                errors.append(f"graph: input {name!r}: {describe_error(error)}")
        if errors:
            raise GraphValidationError(errors)
        return given

    async def start(self, source: Source, request: RunRequest | None = None) -> Run:
        """Start a run.

        :param source: A design graph is duplicated first; a cook graph is
            resumed.
        :param request: What to do.
        :returns: The run, already cooking.
        :raises CookLockedError: If another run uses the cook graph.
        """
        request = request or RunRequest()
        cook_graph = await asyncio.to_thread(self.prepare, source, request, to_run=True)
        store = cook_graph.data.artifacts
        lost = await self._lock(store)
        try:
            await asyncio.to_thread(cook_graph.save)
            previous = await asyncio.to_thread(store.read_runs)
            run = Run(cook_graph, request, self.adapters, self.registry, previous, lost)
        except BaseException:
            await asyncio.to_thread(store.unlock)
            raise
        cook_graph.graph.lock("a run is cooking it")
        self.runs[run.run_id] = run
        # They show the graph as it was before this run.
        self._past = {
            run_id: past
            for run_id, past in self._past.items()
            if past.cook_graph.uid != cook_graph.uid
        }
        run.start(self._forget_finished)
        return run

    async def _lock(self, store: ArtifactStore) -> asyncio.Event:
        """Take the lock of a cook graph, and return what tells that it is lost."""
        loop, lost = asyncio.get_running_loop(), asyncio.Event()
        locking = asyncio.create_task(
            asyncio.to_thread(store.lock, lambda: loop.call_soon_threadsafe(lost.set))
        )
        try:
            await asyncio.shield(locking)
        except asyncio.CancelledError:
            # The thread goes on: a lock that nobody knows of would stay.
            await asyncio.wait([locking])
            if locking.exception() is None:
                await asyncio.to_thread(store.unlock)
            raise
        return lost

    def _forget_finished(self) -> None:
        finished = [run_id for run_id, run in self.runs.items() if run.done]
        for run_id in finished[: max(0, len(finished) - self.keep_finished)]:
            del self.runs[run_id]

    def get(self, run_id: str) -> Run:
        """Return a run that is cooking, or that is kept after its end.

        :raises NotFoundError: If there is none with this id.
        """
        if run_id not in self.runs:
            raise NotFoundError(
                f"There is no run {run_id!r}, or it is finished and was released."
            )
        return self.runs[run_id]

    async def find(self, run_id: str) -> Run | PastRun:
        """Return a run that ``get`` knows, or a finished one of the cook folder.

        :raises NotFoundError: If there is none with this id.
        """
        if run_id in self.runs:
            return self.runs[run_id]
        if run_id not in self._past:
            found = await asyncio.to_thread(self._read_past, run_id)
            kept = list(self._past.items())[1 - KEPT_PAST_RUNS :]
            self._past = {**dict(kept), run_id: found}
        return self._past[run_id]

    def _read_past(self, run_id: str) -> PastRun:
        # The id is a part of the name of a file.
        repository = self.adapters.repository
        cooks = repository.list_cooks(self.cook_folder()) if is_uid(run_id) else ()
        for ref, _ in cooks:
            record = repository.open_data(ref).artifacts.read_run(run_id)
            opened = self.open(ref) if record else None
            if record is not None and isinstance(opened, CookGraph):
                return PastRun(opened, record)
        raise NotFoundError(f"There is no run {run_id!r} in the cook folder.")

    async def close(self) -> None:
        """Cancel the runs that are still cooking."""
        for run in list(self.runs.values()):
            if not run.done:
                with contextlib.suppress(DottyError):
                    await run.cancel()
