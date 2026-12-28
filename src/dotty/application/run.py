"""One execution over a cook graph."""

from __future__ import annotations

# system imports
import asyncio
import logging
from collections.abc import AsyncIterator, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# local imports
from dotty.application.cook_graph import CookGraph
from dotty.application.cook_node import RunTools
from dotty.application.event_log import EventLog, utc_text
from dotty.application.graph import Graph
from dotty.application.orchestrator import Orchestrator, RunAborted, RunOptions
from dotty.application.past_runs import RunData, usage_report
from dotty.application.ports.adapters import Adapters
from dotty.application.ports.cipher import Cipher
from dotty.application.ports.scheduler import Scheduler
from dotty.application.ports.tool_client import ToolClient
from dotty.application.registry import Registry
from dotty.application.scope import Scope, Selection, Settled, select, settled_value
from dotty.application.validation import adapter_of
from dotty.application.value_codec import encode
from dotty.domain.cook_key import digest
from dotty.domain.errors import (
    DottyError,
    GraphValidationError,
    LeaseLostError,
    NotFoundError,
    StoreError,
)
from dotty.domain.events import (
    Event,
    NodeStatus,
    RunFinished,
    RunRecord,
    RunStarted,
    RunState,
)
from dotty.domain.identity import child_uid, is_uid, join_path, new_uid
from dotty.domain.models import ExecutionSpec, GraphBody, GraphSpec, strip_generated
from dotty.domain.services import DataCollection, PrivacyRules
from dotty.domain.usage import UsageReport

_logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RunRequest:
    """How to cook a graph. ``None`` means: as before, or the default."""

    inputs: Mapping[str, Any] | None = None
    text_inputs: Mapping[str, str] | None = None
    context_options: Mapping[str, Any] | None = None
    cook_folder: str | Path | None = None
    scheduler: str | None = None
    max_parallel: int | None = None
    target: str | None = None
    from_node: str | None = None
    recook: Iterable[str] = ()
    recook_downstream: bool = False
    fail_fast: bool = False
    data_collection: DataCollection | None = None
    zdr: bool | None = None
    cipher: Cipher | None = field(default=None, repr=False)
    owner: str | None = None


@dataclass(frozen=True)
class RunResult:
    """How a run ended."""

    run_id: str
    status: RunState
    outputs: dict[str, Any]
    errors: dict[str, str] = field(default_factory=dict)
    usage: UsageReport | None = None
    cook_uid: str = ""
    """Uid of the cook graph, to open it again."""
    cook_path: Path | None = None
    """Its file, or None if it is in a database."""


def _store_failure(errors: BaseExceptionGroup) -> DottyError | None:
    """Return why nothing can be written, if this is what stopped a run."""
    for kind in (LeaseLostError, StoreError):
        found = errors.subgroup(kind)
        while isinstance(found, BaseExceptionGroup):
            found = found.exceptions[0]
        if isinstance(found, DottyError):
            return found
    return None


class _Lookup:
    """Finds the path of a node given by path or by uid."""

    def __init__(self, spec: GraphSpec, runs: Iterable[RunRecord]) -> None:
        self.paths: dict[str, str] = {}
        self._walk(spec.body, spec.uid or "", "")
        for run in runs:
            for uid, status in run.nodes.items():
                self.paths[status.node_path] = uid

    def _walk(self, body: GraphBody, uid: str, path: str) -> None:
        for node in body.nodes:
            node_path = join_path(path, node.name)
            node_uid = child_uid(uid, node.name)
            self.paths[node_path] = node_uid
            if node.body is not None and node.type != "builtin:for-each":
                self._walk(node.body, node_uid, node_path)

    def path(self, text: str) -> str:
        if is_uid(text):
            for path, uid in self.paths.items():
                if uid == text:
                    return path
            raise NotFoundError(f"No node has the uid {text}.")
        return text

    def known(self, text: str) -> str:
        path = self.path(text)
        if path not in self.paths:
            raise NotFoundError(
                f"There is no node {text!r}. Nodes are named by their path, "
                "for example research/summarize."
            )
        return path


class Run(RunData):
    """One execution over a cook graph."""

    def __init__(
        self,
        cook_graph: CookGraph,
        request: RunRequest,
        adapters: Adapters,
        registry: Registry,
        previous: list[RunRecord],
        lost: asyncio.Event,
    ) -> None:
        """Prepare a run. ``RunService`` starts it.

        :param cook_graph: The graph to cook, locked for this run.
        :param request: What was asked.
        :param adapters: The outside world.
        :param registry: Known node types.
        :param previous: Earlier runs of the same cook graph.
        :param lost: Set if another run takes the cook graph over.
        """
        super().__init__(cook_graph, new_uid())
        self._request = request
        self._adapters = adapters
        self._registry = registry
        self._events = EventLog(self._store, self.run_id, adapters.clock)
        spec = cook_graph.spec
        self._spec = spec.with_body(strip_generated(spec.body))
        self._lookup = _Lookup(self._spec, previous)
        self._cooked_uids = {
            uid
            for run in previous
            for uid, status in run.nodes.items()
            if status.cook_id is not None
        }
        self._statuses: dict[str, NodeStatus] = {}
        self._baseline: dict[str, NodeStatus] = {}
        self._state: RunState = "cooking"
        self._outputs: dict[str, Any] = {}
        self._stored_outputs: dict[str, Any] = {}
        self._error: str | None = None
        self._started_at = utc_text(adapters.clock)
        self._finished_at: str | None = None
        self._cancelled = False
        self._lost = lost
        self._main: asyncio.Task[None] | None = None
        self.recook = frozenset(self._lookup.known(name) for name in request.recook)
        self.selection = self._select()

    def _select(self) -> Selection | None:
        request = self._request
        if request.target and request.from_node:
            raise GraphValidationError(
                ["graph: give either a target or a from_node, not both"]
            )
        name = request.target or request.from_node
        if not name:
            return None
        return select(
            self._spec.body,
            self._registry,
            self._lookup.path(name),
            downstream=request.from_node is not None,
        )

    # Queries

    @property
    def graph(self) -> Graph:
        """A read-only view of the graph, with its generated nodes."""
        view = Graph.from_spec(self._spec, self._registry)
        view.lock("it is a view of a run; change the cook graph after it")
        return view

    def status(self, node: str | None = None) -> RunRecord | NodeStatus:
        """Return the state of the run, or of one node.

        :param node: Path or uid of a node.
        :raises NotFoundError: If there is no such node.
        """
        statuses = {**self._baseline, **self._statuses}
        if node is not None:
            for path, status in statuses.items():
                if node in (path, status.node_uid):
                    return status
            raise NotFoundError(f"There is no node {node!r} in this run.")
        return self._record(statuses)

    def _record(self, statuses: Mapping[str, NodeStatus]) -> RunRecord:
        return RunRecord(
            run_id=self.run_id,
            cook_uid=self.cook_graph.uid,
            status=self._state,
            started_at=self._started_at,
            finished_at=self._finished_at,
            outputs=self._stored_outputs,
            error=self._error,
            nodes={item.node_uid: item for item in statuses.values()},
        )

    def usage(self, node: str | None = None) -> UsageReport:
        """Return what was consumed so far.

        :param node: Path or uid of a node, or None for the whole run.
        """
        if node is not None and is_uid(node):
            node = self.status(node).node_path
        return usage_report(self._statuses.values(), node)

    async def events(self, after: int = 0) -> AsyncIterator[Event]:
        """Yield every event, then follow the run until it ends.

        The cook graph can be cooked again as soon as this is over.

        :param after: Skip events up to this number.
        """
        async for event in self._events.follow(after):
            yield event
        if self._main is not None:
            await asyncio.wait([self._main])

    @property
    def done(self) -> bool:
        """Whether the run is finished."""
        return self._main is not None and self._main.done()

    async def result(self) -> RunResult:
        """Wait for the end of the run.

        :returns: Its outputs, and the error of each node that failed.
        """
        if self._main is not None:
            await asyncio.shield(self._main)
        return RunResult(
            run_id=self.run_id,
            status=self._state,
            outputs=self._outputs,
            errors={
                path: status.error or ""
                for path, status in self._statuses.items()
                if status.status == "failed"
            },
            usage=self.usage(),
            cook_uid=self.cook_graph.uid,
            cook_path=self.cook_graph.path,
        )

    async def cancel(self) -> None:
        """Stop the run and wait until everything has stopped."""
        self._cancelled = True
        if self._cooking is not None:
            self._cooking.cancel()
        if self._main is not None:
            await asyncio.shield(self._main)

    # Cooking

    _cooking: asyncio.Task[None] | None = None

    def start(self, on_end: Callable[[], None]) -> None:
        """Start cooking in the background.

        :param on_end: Called when the run is finished, whatever its state.
        """
        self._main = asyncio.get_running_loop().create_task(self._run())
        self._main.add_done_callback(lambda task: on_end())

    def _tools(
        self,
        orchestrator: list[Orchestrator],
        scheduler: Callable[[str], Scheduler],
        tool_client: ToolClient,
    ) -> RunTools:
        info = self.cook_graph.info
        return RunTools(
            run_id=self.run_id,
            registry=self._registry,
            data=self.cook_graph.data,
            adapters=self._adapters,
            events=self._events,
            scheduler=scheduler,
            tools=tool_client,
            slots=asyncio.Semaphore(info.max_parallel),
            usage=self.usage,
            cooked_before=self._cooked_uids.__contains__,
            set_state=lambda *args: orchestrator[0].set_state(*args),
            encrypted=self.cook_graph.repository.encrypted,
            privacy=PrivacyRules(data_collection=info.data_collection, zdr=info.zdr),
        )

    def _root(self, selection: Selection | None) -> Scope:
        info, spec = self.cook_graph.info, self._spec
        inputs: dict[str, Settled] = {}
        for name, port in spec.inputs.items():
            if name not in info.inputs and not port.has_default:
                continue
            value = info.inputs.get(name, port.default)
            inputs[name] = settled_value(value, digest(value))
        execution = spec.execution
        return Scope(
            path="",
            uid=spec.uid or "",
            body=spec.body,
            inputs=inputs,
            execution=execution.merged_into(ExecutionSpec()),
            context_options={**spec.context_options, **info.context_options},
            selection=selection,
        )

    async def _run(self) -> None:
        clients: dict[str, Scheduler] = {}
        tool_client = self._adapters.tool_client()
        info = self.cook_graph.info

        def scheduler(name: str) -> Scheduler:
            name = info.scheduler or name
            if name not in clients:
                make = self._adapters.schedulers[name]
                clients[name] = make(info.max_parallel)
            return clients[name]

        holder: list[Orchestrator] = []
        tools = self._tools(holder, scheduler, tool_client)
        options = RunOptions(
            recook=self.recook,
            recook_downstream=self._request.recook_downstream,
            fail_fast=self._request.fail_fast,
        )
        holder.append(Orchestrator(tools, options, self._statuses, self._body_changed))
        try:
            async with asyncio.TaskGroup() as group:
                group.create_task(self._events.write())
                try:
                    await self._look(tools)
                    path = self.cook_graph.path
                    self._events.emit(
                        RunStarted,
                        self.cook_graph.uid,
                        "",
                        cook_path=str(path) if path else None,
                    )
                    self._cooking = group.create_task(self._cook(holder[0], group))
                    if self._cancelled:
                        self._cooking.cancel()
                    await self._wait(self._cooking)
                    if self._cooking.cancelled():
                        self._state = "cancelled"
                    if self.selection is not None:
                        await self._look(tools)
                    await self._finish()
                finally:
                    self._events.close()
        except BaseExceptionGroup as errors:
            self._state = "failed"
            self._error = "; ".join(str(item) for item in errors.exceptions)
            _logger.error(
                "Run %s stopped on an internal error",
                self.run_id,
                exc_info=not self.cook_graph.repository.encrypted,
            )
            if (failure := _store_failure(errors)) is not None:
                raise failure from None
            raise
        finally:
            for client in clients.values():
                await client.close()
            await tool_client.close()
            self.cook_graph.graph.unlock()
            await asyncio.to_thread(self._store.unlock)

    async def _wait(self, cooking: asyncio.Task[None]) -> None:
        """Wait for the end of the cooking, and stop it if the lock is lost.

        :raises LeaseLostError: If it is.
        """
        lost = asyncio.create_task(self._lost.wait())
        try:
            await asyncio.wait([cooking, lost], return_when=asyncio.FIRST_COMPLETED)
            if self._lost.is_set():
                cooking.cancel()
            await asyncio.wait([cooking])
        finally:
            lost.cancel()
        if self._lost.is_set():
            raise LeaseLostError(
                f"The run {self.run_id} stopped: another one took the cook graph "
                "over, or it was deleted. Open it again to see its results."
            )

    async def _look(self, tools: RunTools) -> None:
        """Find the status of nodes that this run did not reach."""
        found: dict[str, NodeStatus] = {}
        dry = Orchestrator(tools, RunOptions(dry=True), found, lambda path, body: None)
        scope = self._root(None)
        scope.body = strip_generated(scope.body)
        await dry.cook_scope(scope)
        self._baseline = found

    async def _cook(self, orchestrator: Orchestrator, group: asyncio.TaskGroup) -> None:
        scope = self._root(self.selection)
        state: RunState = "failed"
        try:
            ended = await orchestrator.cook_scope(scope)
            state = "failed" if ended == "failed" else "cooked"
        except asyncio.CancelledError:
            if not self._cancelled:
                raise
            state = "cancelled"
            if (task := asyncio.current_task()) is not None:
                task.uncancel()
        except BaseExceptionGroup as errors:
            aborted, others = errors.split(RunAborted)
            if others is not None:
                raise others from None
            if aborted is not None:
                self._error = "Stopped at the first failure."
        except RunAborted:
            self._error = "Stopped at the first failure."
        orchestrator.cancel_unfinished()
        outputs = await orchestrator.gather_outputs(scope)
        values = self.cook_graph.data.values
        for name, item in outputs.items():
            if item.state != "value" or item.load is None:
                continue
            kind = self._spec.outputs[name].type
            value = await item.load()
            self._outputs[name] = adapter_of(kind).validate_python(value)
            self._stored_outputs[name] = await asyncio.to_thread(
                encode, values, kind, value
            )
        self._state = state

    async def _finish(self) -> None:
        self._finished_at = utc_text(self._adapters.clock)
        await self._save()
        statuses = {**self._baseline, **self._statuses}
        await asyncio.to_thread(
            self._store.write_run,
            self._record(
                {
                    path: status
                    for path, status in statuses.items()
                    if status.status not in ("idle", "dirty")
                }
            ),
        )
        self._events.emit(
            RunFinished,
            self.cook_graph.uid,
            "",
            status=self._state,
            outputs=self._stored_outputs,
            error=self._error,
            usage=self.usage(),
        )

    def _body_changed(self, path: str, body: GraphBody) -> None:
        """Put the new body of a graph back in the whole description."""

        def rebuild(current: GraphBody, parts: list[str]) -> GraphBody:
            if not parts:
                return body
            nodes = tuple(
                (
                    node.model_copy(update={"body": rebuild(node.body, parts[1:])})
                    if node.name == parts[0] and node.body is not None
                    else node
                )
                for node in current.nodes
            )
            return current.model_copy(update={"nodes": nodes})

        parts = path.split("/") if path else []
        self._spec = self._spec.with_body(rebuild(self._spec.body, parts))

    async def _save(self) -> None:
        graph = self.cook_graph.graph
        graph.unlock()
        graph.replace_spec(self._spec)
        graph.lock("a run is cooking it")
        await asyncio.shield(asyncio.to_thread(self.cook_graph.save))
