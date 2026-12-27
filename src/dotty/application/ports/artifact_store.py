"""Cook files and the data of cook graphs.

The methods are synchronous and thread-safe. The application calls them in
worker threads, so that they never block the event loop.
"""

from __future__ import annotations

# system imports
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

# local imports
from dotty.application.ports.cipher import Cipher
from dotty.application.ports.value_store import ValueStore
from dotty.domain.events import CookRecord, Event, RunRecord


class ArtifactStore(Protocol):
    """The data of one cook graph."""

    def lock(self) -> None:
        """Take the lock of the cook graph.

        :raises CookLockedError: If another run holds it.
        """
        ...

    def unlock(self) -> None:
        """Release the lock."""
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


class CookRepository(Protocol):
    """Cook files, and the data folder next to each."""

    @property
    def encrypted(self) -> bool:
        """Whether cook files and their data are encrypted."""
        ...

    def with_cipher(self, cipher: Cipher) -> CookRepository:
        """Return the same repository, encrypting with a cipher."""
        ...

    def create(
        self, folder: Path, stem: str, time: datetime, graph: dict[str, Any]
    ) -> Path:
        """Write a new cook file, under a name that is not taken.

        :param folder: Created if missing.
        :param stem: Name of the design graph.
        :param time: Local time to put in the name.
        """
        ...

    def save(self, path: Path, graph: dict[str, Any]) -> None:
        """Replace a graph file atomically."""
        ...

    def read(self, path: Path) -> dict[str, Any]:
        """Read a graph file. A design graph is never encrypted.

        :raises NotFoundError: If it does not exist.
        :raises GraphValidationError: If it is not a JSON object.
        :raises EncryptionError: If it needs a cipher, or another one, or is a
            cook file that should be encrypted and is not.
        """
        ...

    def list_files(self, folder: Path) -> list[Path]:
        """Return the graph files of a folder."""
        ...

    def open_data(self, path: Path) -> CookData:
        """Open the data of a cook file, creating its folder."""
        ...
