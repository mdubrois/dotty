"""Shows cook graphs and their finished runs, from what is stored."""

from __future__ import annotations

# system imports
import asyncio
import re
from collections.abc import AsyncIterator, Iterable

# third-party imports
from pydantic import BaseModel, ConfigDict

# local imports
from dotty.application.cook_graph import CookGraph
from dotty.application.graph import Graph
from dotty.domain.errors import NotFoundError
from dotty.domain.events import CookRecord, Event, NodeStatus, RunRecord, RunState
from dotty.domain.identity import is_inside, is_uid
from dotty.domain.messages import Message
from dotty.domain.usage import TokenUsage, UsageReport, total_usage

_DIGEST = re.compile(r"[0-9a-f]{64}")


class CookSummary(BaseModel):
    """What a list of cook graphs shows of one."""

    model_config = ConfigDict(frozen=True)

    cook_uid: str
    name: str
    file: str | None
    """Name of the cook file, if it has one."""
    path: str | None
    """Full path of the cook file, if it has one."""
    created_at: str
    run_id: str | None = None
    """The run that is cooking it, else the last one that finished."""
    started_at: str | None = None
    status: RunState | None = None


def usage_report(statuses: Iterable[NodeStatus], node: str | None) -> UsageReport:
    """Return what some nodes consumed.

    :param node: Path of a node, to count only it and what it contains.
    """
    spent: list[tuple[TokenUsage, str]] = []
    cached: list[tuple[TokenUsage, str]] = []
    for status in statuses:
        if status.usage is None or status.container:
            continue
        path = status.node_path
        if node is None or path == node or is_inside(path, node):
            target = cached if status.from_cache else spent
            target.append((status.usage, status.category))
    return UsageReport(spent=total_usage(spent), from_cache=total_usage(cached))


class RunData:
    """Reads what the nodes of a cook graph stored."""

    def __init__(self, cook_graph: CookGraph, run_id: str) -> None:
        """Create the reader.

        :param cook_graph: The graph that was cooked.
        :param run_id: One of its runs.
        """
        self.cook_graph = cook_graph
        self.run_id = run_id
        self._store = cook_graph.data.artifacts

    async def record(self, cook_id: str) -> CookRecord:
        """Return a cook record.

        :raises NotFoundError: If there is none with this id.
        """
        found = await asyncio.to_thread(self._store.read_record, cook_id)
        if found is None:
            raise NotFoundError(f"There is no cook record {cook_id!r}.")
        return found

    async def message(self, key: str) -> Message:
        """Return a message that a cook record refers to.

        :param key: One of the ``items`` of a reference to messages.
        :raises NotFoundError: If there is none with this digest.
        """
        if not _DIGEST.fullmatch(key):
            raise NotFoundError(f"{key!r} is not the digest of a message.")
        values = self.cook_graph.data.values
        return Message.model_validate(await asyncio.to_thread(values.get_message, key))


class PastRun(RunData):
    """A finished run, read from its cook graph."""

    def __init__(self, cook_graph: CookGraph, record: RunRecord) -> None:
        """Create the view of a run.

        :param cook_graph: The graph, as it is now.
        :param record: How the run ended.
        """
        super().__init__(cook_graph, record.run_id)
        self._record = record
        cook_graph.graph.lock("it is a view of a run")

    @property
    def graph(self) -> Graph:
        """The cook graph as it is now, even if the run cooked an earlier one."""
        return self.cook_graph.graph

    def status(self, node: str | None = None) -> RunRecord | NodeStatus:
        """Return the state of the run, or of one node.

        :param node: Path or uid of a node.
        :raises NotFoundError: If there is no such node.
        """
        if node is None:
            return self._record
        for status in self._record.nodes.values():
            if node in (status.node_path, status.node_uid):
                return status
        raise NotFoundError(f"There is no node {node!r} in this run.")

    def usage(self, node: str | None = None) -> UsageReport:
        """Return what the run consumed.

        :param node: Path or uid of a node, or None for the whole run.
        """
        if node is not None and is_uid(node):
            node = self.status(node).node_path
        return usage_report(self._record.nodes.values(), node)

    async def events(self, after: int = 0) -> AsyncIterator[Event]:
        """Yield the stored events.

        :param after: Skip events up to this number.
        """
        events, _ = await asyncio.to_thread(self._store.read_events, self.run_id, 0)
        for event in events:
            if event.seq > after:
                yield event
