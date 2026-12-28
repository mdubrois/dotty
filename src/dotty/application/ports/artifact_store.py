"""Cook files and the data of cook graphs.

The methods are synchronous and thread-safe. The application calls them in
worker threads, so that they never block the event loop.
"""

from __future__ import annotations

# system imports
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol, TypeAlias
from uuid import UUID

# local imports
from dotty.application.ports.cipher import Cipher
from dotty.application.ports.value_store import ValueStore
from dotty.domain.errors import NotFoundError
from dotty.domain.events import CookRecord, Event, RunRecord

CookRef: TypeAlias = Path | UUID
"""What a cook graph is found by: its file, or its uid in a database."""


def no_cook(ref: CookRef) -> NotFoundError:
    """Return the error for a cook graph that is missing, or of another owner."""
    return NotFoundError(f"There is no cook graph {ref}.")


class ArtifactStore(Protocol):
    """The data of one cook graph.

    Only the holder of the lock may write.
    """

    event_interval: float
    """Seconds during which events are grouped, before they are stored."""

    def lock(self, on_lost: Callable[[], None] | None = None) -> None:
        """Take the lock of the cook graph.

        :param on_lost: Called from any thread, once, if another run takes the
            lock over. Nothing can be written any more.
        :raises CookLockedError: If another run holds it.
        :raises CookChangedError: If the graph changed since it was read.
        """
        ...

    def unlock(self) -> None:
        """Release the lock."""
        ...

    def write_graph(self, graph: dict[str, Any]) -> None:
        """Replace the cook graph, atomically."""
        ...

    def write_record(
        self,
        record: CookRecord,
        logs: Sequence[dict[str, Any]] = (),
        *,
        clear_started: bool = False,
    ) -> None:
        """Store the end of a cook.

        :param record: It becomes the current result of its cook key, if it cooked.
        :param logs: What the node logged.
        :param clear_started: Also forget that an action began.
        """
        ...

    def read_record(self, cook_id: str) -> CookRecord | None:
        """Return a cook record, or None."""
        ...

    def find_cached(self, cook_key: str) -> CookRecord | None:
        """Return the current result of a cook key, or None."""
        ...

    def mark_started(self, cook_key: str, cook_id: str) -> None:
        """Record, durably, that an action is about to begin."""
        ...

    def has_started(self, cook_key: str) -> bool:
        """Tell whether an action began and has no result."""
        ...

    def write_insertion(self, cook_key: str, data: dict[str, Any]) -> None:
        """Store the node that a hook inserted."""
        ...

    def read_insertion(self, cook_key: str) -> dict[str, Any] | None:
        """Return the node that a hook inserted, or None."""
        ...

    def read_log(self, cook_id: str) -> list[dict[str, Any]]:
        """Return the logs of a cook."""
        ...

    def write_run(self, record: RunRecord) -> None:
        """Store the state of a run."""
        ...

    def read_run(self, run_id: str) -> RunRecord | None:
        """Return a run, or None."""
        ...

    def read_runs(self) -> list[RunRecord]:
        """Return every run of the cook graph, oldest first."""
        ...

    def append_events(self, run_id: str, events: list[Event]) -> None:
        """Add events to a run."""
        ...

    def read_events(self, run_id: str, cursor: int) -> tuple[list[Event], int]:
        """Return the events after a cursor, and the next cursor.

        :param cursor: 0 to read from the start, else a returned cursor.
        """
        ...


@dataclass(frozen=True)
class CookData:
    """The two stores of a cook graph."""

    artifacts: ArtifactStore
    values: ValueStore


@dataclass(frozen=True)
class StoredCook:
    """A graph as it was read.

    ``revision`` changes each time a cook graph is written, where a store counts it.
    """

    graph: dict[str, Any]
    revision: int = 0


class CookRepository(Protocol):
    """Where cook graphs and their data are."""

    @property
    def encrypted(self) -> bool:
        """Whether cook graphs and their data are encrypted."""
        ...

    def with_cipher(self, cipher: Cipher) -> CookRepository:
        """Return the same repository, encrypting with a cipher."""
        ...

    def create(
        self,
        graph: dict[str, Any],
        *,
        name: str,
        time: datetime,
        folder: Path,
        owner: str | None = None,
    ) -> CookRef:
        """Store a new cook graph.

        :param graph: Its description, with its uid.
        :param name: Name of the design graph.
        :param time: Local time to put in the name of its file, if it has one.
        :param folder: For its file. Created if missing.
        :param owner: The only one who can open it, or None for anyone.
        """
        ...

    def read(self, ref: CookRef, *, owner: str | None = None) -> StoredCook:
        """Read a cook graph, or the file of a design graph, never encrypted.

        :raises NotFoundError: If it does not exist, or has another owner.
        :raises GraphValidationError: If it is not a JSON object.
        :raises EncryptionError: If it needs a cipher, or another one, or is a
            cook graph that should be encrypted and is not.
        """
        ...

    def find(self, uid: str, folder: Path) -> CookRef:
        """Return where the cook graph with a uid is.

        :param folder: Where cook files are.
        :raises NotFoundError: If a store of files has none.
        """
        ...

    def list_cooks(self, folder: Path) -> Iterator[tuple[CookRef, dict[str, Any]]]:
        """Yield the cook graphs that can be read, with their description.

        :param folder: Where cook files are.
        :raises DottyError: If this repository does not list them.
        """
        ...

    def open_data(self, ref: CookRef, revision: int = 0) -> CookData:
        """Open the data of a cook graph.

        :param revision: The one that was read, to notice later changes.
        """
        ...

    def delete(self, ref: CookRef, *, owner: str | None = None) -> None:
        """Delete a cook graph and all its data.

        :raises NotFoundError: If it does not exist, or has another owner.
        """
        ...

    def delete_all(self, *, owner: str) -> int:
        """Delete the cook graphs of an owner, and return how many there were."""
        ...


class StoreSettings(Protocol):
    """A store that ``Engine`` can be given instead of a name."""

    def repository(self, inline_limit: int) -> CookRepository:
        """Return the cook graphs of this store.

        :param inline_limit: Largest JSON size kept in cook records.
        """
        ...
