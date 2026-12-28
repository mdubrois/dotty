"""Cook data as files: one per record, message, cache entry and log."""

from __future__ import annotations

# system imports
import json
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

# local imports
from dotty.adapters.outbound.files import FileLock, write_bytes
from dotty.adapters.outbound.vault import COOK_FILE, Vault
from dotty.domain.events import CookRecord, Event, RunRecord, parse_event
from dotty.domain.messages import Json


class FilesystemArtifactStore:
    """Data of one cook graph, as JSON files."""

    event_interval = 0.0

    def __init__(self, cook_file: Path, vault: Vault) -> None:
        """Open the store.

        :param cook_file: File of the cook graph. Its data folder is beside it.
        :param vault: Encrypts the files, or not.
        """
        self._cook_file = cook_file
        self._folder = folder = cook_file.with_suffix("")
        self._vault = vault
        for name in ("artifacts", "cache", "runs"):
            (folder / name).mkdir(parents=True, exist_ok=True)
        self._lock = FileLock(folder / "lock")

    def lock(self, on_lost: Callable[[], None] | None = None) -> None:
        """Take the lock of the cook graph. The system never takes it back.

        :raises CookLockedError: If another run holds it.
        """
        self._lock.lock()

    def unlock(self) -> None:
        """Release the lock."""
        self._lock.unlock()

    def write_graph(self, graph: dict[str, Any]) -> None:
        """Replace the cook file atomically."""
        self._vault.write_json(self._cook_file, graph, COOK_FILE)

    def _write(self, name: str, value: Json, *, durable: bool = False) -> None:
        self._vault.write_json(self._folder / name, value, name, durable=durable)

    def _read(self, name: str) -> Json:
        return self._vault.read_json(self._folder / name, name)

    def _cache(self, cook_key: str, suffix: str) -> str:
        return f"cache/{self._vault.name(cook_key)}.{suffix}"

    def write_record(
        self,
        record: CookRecord,
        logs: Sequence[dict[str, Any]] = (),
        *,
        clear_started: bool = False,
    ) -> None:
        """Store the end of a cook. The record goes first: the rest needs it."""
        name = f"artifacts/{record.cook_id}.json"
        self._write(name, record.model_dump(mode="json"))
        if logs:
            self._write_log(record.cook_id, logs)
        if record.status == "cooked":
            cached = self._cache(record.cook_key, "json")
            self._write(cached, {"cook_id": record.cook_id})
        if clear_started:
            started = self._folder / self._cache(record.cook_key, "started")
            started.unlink(missing_ok=True)

    def read_record(self, cook_id: str) -> CookRecord | None:
        """Return a cook record, or None."""
        if Path(cook_id).name != cook_id:
            return None
        data = self._read(f"artifacts/{cook_id}.json")
        return CookRecord.model_validate(data) if data else None

    def find_cached(self, cook_key: str) -> CookRecord | None:
        """Return the current result of a cook key, or None."""
        data = self._read(self._cache(cook_key, "json"))
        return self.read_record(data["cook_id"]) if data else None

    def mark_started(self, cook_key: str, cook_id: str) -> None:
        """Record on the disk that an action is about to begin."""
        name = self._cache(cook_key, "started")
        self._write(name, {"cook_id": cook_id}, durable=True)

    def has_started(self, cook_key: str) -> bool:
        """Tell whether an action began and has no result."""
        return (self._folder / self._cache(cook_key, "started")).exists()

    def write_insertion(self, cook_key: str, data: dict[str, Any]) -> None:
        """Store the node that a hook inserted."""
        self._write(self._cache(cook_key, "insertion.json"), data)

    def read_insertion(self, cook_key: str) -> dict[str, Any] | None:
        """Return the node that a hook inserted, or None."""
        return self._read(self._cache(cook_key, "insertion.json"))

    def _write_log(self, cook_id: str, entries: Sequence[dict[str, Any]]) -> None:
        text = "".join(
            f"{json.dumps(entry, ensure_ascii=False)}\n" for entry in entries
        )
        name = f"artifacts/{cook_id}.log.ndjson"
        data = self._vault.seal(text.encode("utf-8", "surrogatepass"), name)
        write_bytes(self._folder / name, data)

    def read_log(self, cook_id: str) -> list[dict[str, Any]]:
        """Return the logs of a cook."""
        name = f"artifacts/{cook_id}.log.ndjson"
        path = self._folder / name
        if not path.exists():
            return []
        data = self._vault.open(path.read_bytes(), name)
        text = data.decode("utf-8", "surrogatepass")
        return [json.loads(line) for line in text.split("\n") if line]

    def _run(self, run_id: str) -> str:
        name = f"runs/{run_id}"
        (self._folder / name).mkdir(exist_ok=True)
        return name

    def write_run(self, record: RunRecord) -> None:
        """Store the state of a run."""
        name = f"{self._run(record.run_id)}/run.json"
        self._write(name, record.model_dump(mode="json"))

    def read_run(self, run_id: str) -> RunRecord | None:
        """Return a run, or None."""
        if Path(run_id).name != run_id:
            return None
        data = self._read(f"runs/{run_id}/run.json")
        return RunRecord.model_validate(data) if data else None

    def read_runs(self) -> list[RunRecord]:
        """Return every run, oldest first."""
        paths = (self._folder / "runs").glob("*/run.json")
        found = [self._read(f"runs/{path.parent.name}/run.json") for path in paths]
        records = [RunRecord.model_validate(data) for data in found if data]
        return sorted(records, key=lambda record: record.started_at)

    def append_events(self, run_id: str, events: list[Event]) -> None:
        """Add events to a run."""
        name = f"{self._run(run_id)}/events.ndjson"
        lines = "".join(
            f"{self._vault.seal_line(event.model_dump_json(), name)}\n"
            for event in events
        )
        with (self._folder / name).open("ab") as file:
            file.write(lines.encode("utf-8", "surrogatepass"))

    def read_events(self, run_id: str, cursor: int) -> tuple[list[Event], int]:
        """Return the events after a position in the file."""
        name = f"runs/{run_id}/events.ndjson"
        path = self._folder / name
        if not path.exists():
            return [], cursor
        with path.open("rb") as file:
            file.seek(cursor)
            data = file.read()
        data = data[: data.rfind(b"\n") + 1]
        lines = data.decode("utf-8", "surrogatepass").split("\n")
        events = [
            parse_event(json.loads(self._vault.open_line(line, name)))
            for line in lines
            if line
        ]
        return events, cursor + len(data)
