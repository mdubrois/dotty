"""Cook data in one SQLite database per data folder.

Large values stay in Parquet files, which any tool can read.
"""

from __future__ import annotations

# system imports
import json
import sqlite3
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

# local imports
from dotty.adapters.outbound.files import FileLock
from dotty.adapters.outbound.value_store import ParquetValueStore
from dotty.adapters.outbound.vault import COOK_FILE, Vault
from dotty.domain.events import CookRecord, Event, RunRecord, parse_event

DATABASE = "data.sqlite"
_SCHEMA = """
CREATE TABLE IF NOT EXISTS records (cook_id TEXT PRIMARY KEY, data TEXT);
CREATE TABLE IF NOT EXISTS cache (cook_key TEXT PRIMARY KEY, cook_id TEXT);
CREATE TABLE IF NOT EXISTS started (cook_key TEXT PRIMARY KEY, cook_id TEXT);
CREATE TABLE IF NOT EXISTS insertions (cook_key TEXT PRIMARY KEY, data TEXT);
CREATE TABLE IF NOT EXISTS logs (cook_id TEXT PRIMARY KEY, data TEXT);
CREATE TABLE IF NOT EXISTS messages (digest TEXT PRIMARY KEY, data TEXT);
CREATE TABLE IF NOT EXISTS runs
    (run_id TEXT PRIMARY KEY, started_at TEXT, data TEXT);
CREATE TABLE IF NOT EXISTS events
    (run_id TEXT, seq INTEGER, data TEXT, PRIMARY KEY (run_id, seq));
"""


class SqliteArtifactStore:
    """Data of one cook graph, in a database.

    The database stays open while the lock is held, that is during a run. The rest
    of the time it is opened for each use, so that a server that remembers many
    cook graphs keeps no file open.
    """

    event_interval = 0.0

    def __init__(self, cook_file: Path, vault: Vault) -> None:
        """Create the database if needed.

        :param cook_file: File of the cook graph. Its data folder is beside it.
        :param vault: Encrypts what the database holds, or not.
        """
        self._cook_file = cook_file
        folder = cook_file.with_suffix("")
        self._path = folder / DATABASE
        self._vault = vault
        self._lock = FileLock(folder / "lock")
        self._mutex = threading.Lock()
        self._open: sqlite3.Connection | None = None
        with closing(self._connect()) as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.executescript(_SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            self._path, check_same_thread=False, isolation_level=None
        )
        connection.execute("PRAGMA synchronous=FULL")
        return connection

    def lock(self, on_lost: Callable[[], None] | None = None) -> None:
        """Take the lock of the cook graph, and keep the database open.

        The system never takes it back.

        :raises CookLockedError: If another run holds it.
        """
        self._lock.lock()
        try:
            with self._mutex:
                self._open = self._connect()
        except BaseException:
            self._lock.unlock()
            raise

    def unlock(self) -> None:
        """Close the database and release the lock."""
        with self._mutex:
            connection, self._open = self._open, None
            if connection is not None:
                connection.close()
        self._lock.unlock()

    def write_graph(self, graph: dict[str, Any]) -> None:
        """Replace the cook file atomically."""
        self._vault.write_json(self._cook_file, graph, COOK_FILE)

    @contextmanager
    def _database(self) -> Iterator[sqlite3.Connection]:
        with self._mutex:
            if self._open is not None:
                yield self._open
                return
            with closing(self._connect()) as connection:
                yield connection

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        """Write everything or nothing."""
        with self._database() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                yield connection
            except BaseException:
                connection.execute("ROLLBACK")
                raise
            connection.execute("COMMIT")

    def _write(self, statement: str, *rows: tuple[Any, ...]) -> None:
        with self._transaction() as connection:
            connection.executemany(statement, rows)

    def _read(self, query: str, *values: str | int) -> list[tuple[Any, ...]]:
        with self._database() as connection:
            return connection.execute(query, values).fetchall()

    def _seal(self, text: str, table: str, key: str) -> str:
        return self._vault.seal_line(text, f"{table}/{key}")

    def _unseal(self, text: str, table: str, key: str) -> str:
        return self._vault.open_line(text, f"{table}/{key}")

    def _find(self, query: str, table: str, key: str) -> str | None:
        """Return the text in the only row of a key, or None."""
        rows = self._read(query, key)
        return self._unseal(rows[0][0], table, key) if rows else None

    def write_record(
        self,
        record: CookRecord,
        logs: Sequence[dict[str, Any]] = (),
        *,
        clear_started: bool = False,
    ) -> None:
        """Store the end of a cook, in one transaction."""
        cook_id, key = record.cook_id, self._vault.name(record.cook_key)
        data = self._seal(record.model_dump_json(), "records", cook_id)
        with self._transaction() as connection:
            connection.execute(
                "INSERT OR REPLACE INTO records VALUES (?, ?)", (cook_id, data)
            )
            if logs:
                text = self._seal(json.dumps(logs), "logs", cook_id)
                connection.execute(
                    "INSERT OR REPLACE INTO logs VALUES (?, ?)", (cook_id, text)
                )
            if record.status == "cooked":
                cached = self._seal(cook_id, "cache", key)
                connection.execute(
                    "INSERT OR REPLACE INTO cache VALUES (?, ?)", (key, cached)
                )
            if clear_started:
                connection.execute("DELETE FROM started WHERE cook_key=?", (key,))

    def read_record(self, cook_id: str) -> CookRecord | None:
        """Return a cook record, or None."""
        query = "SELECT data FROM records WHERE cook_id=?"
        text = self._find(query, "records", cook_id)
        return CookRecord.model_validate_json(text) if text else None

    def find_cached(self, cook_key: str) -> CookRecord | None:
        """Return the current result of a cook key, or None."""
        query = "SELECT cook_id FROM cache WHERE cook_key=?"
        cook_id = self._find(query, "cache", self._vault.name(cook_key))
        return self.read_record(cook_id) if cook_id else None

    def mark_started(self, cook_key: str, cook_id: str) -> None:
        """Record on the disk that an action is about to begin."""
        key = self._vault.name(cook_key)
        self._write("INSERT OR REPLACE INTO started VALUES (?, ?)", (key, cook_id))

    def has_started(self, cook_key: str) -> bool:
        """Tell whether an action began and has no result."""
        key = self._vault.name(cook_key)
        return bool(self._read("SELECT 1 FROM started WHERE cook_key=?", key))

    def write_insertion(self, cook_key: str, data: dict[str, Any]) -> None:
        """Store the node that a hook inserted."""
        key = self._vault.name(cook_key)
        value = self._seal(json.dumps(data), "insertions", key)
        self._write("INSERT OR REPLACE INTO insertions VALUES (?, ?)", (key, value))

    def read_insertion(self, cook_key: str) -> dict[str, Any] | None:
        """Return the node that a hook inserted, or None."""
        query = "SELECT data FROM insertions WHERE cook_key=?"
        text = self._find(query, "insertions", self._vault.name(cook_key))
        return json.loads(text) if text else None

    def read_log(self, cook_id: str) -> list[dict[str, Any]]:
        """Return the logs of a cook."""
        text = self._find("SELECT data FROM logs WHERE cook_id=?", "logs", cook_id)
        return json.loads(text) if text else []

    def write_message(self, name: str, message: dict[str, Any]) -> None:
        """Store a message, unless it is there already."""
        if self._read("SELECT 1 FROM messages WHERE digest=?", name):
            return
        value = self._seal(json.dumps(message), "messages", name)
        self._write("INSERT OR IGNORE INTO messages VALUES (?, ?)", (name, value))

    def read_message(self, name: str) -> dict[str, Any] | None:
        """Return a message, or None."""
        query = "SELECT data FROM messages WHERE digest=?"
        text = self._find(query, "messages", name)
        return json.loads(text) if text else None

    def write_run(self, record: RunRecord) -> None:
        """Store the state of a run."""
        data = self._seal(record.model_dump_json(), "runs", record.run_id)
        self._write(
            "INSERT OR REPLACE INTO runs VALUES (?, ?, ?)",
            (record.run_id, record.started_at, data),
        )

    def read_run(self, run_id: str) -> RunRecord | None:
        """Return a run, or None."""
        text = self._find("SELECT data FROM runs WHERE run_id=?", "runs", run_id)
        return RunRecord.model_validate_json(text) if text else None

    def read_runs(self) -> list[RunRecord]:
        """Return every run, oldest first."""
        rows = self._read("SELECT data, run_id FROM runs ORDER BY started_at")
        return [
            RunRecord.model_validate_json(self._unseal(data, "runs", run_id))
            for data, run_id in rows
        ]

    def append_events(self, run_id: str, events: list[Event]) -> None:
        """Add events to a run."""
        rows = [
            (run_id, event.seq, self._seal(event.model_dump_json(), "events", run_id))
            for event in events
        ]
        self._write("INSERT INTO events VALUES (?, ?, ?)", *rows)

    def read_events(self, run_id: str, cursor: int) -> tuple[list[Event], int]:
        """Return the events after a sequence number."""
        rows = self._read(
            "SELECT data FROM events WHERE run_id=? AND seq>? ORDER BY seq",
            run_id,
            cursor,
        )
        events = [
            parse_event(json.loads(self._unseal(row[0], "events", run_id)))
            for row in rows
        ]
        return events, events[-1].seq if events else cursor


class SqliteValueStore(ParquetValueStore):
    """Messages in the database, and large values as Parquet files."""

    def __init__(
        self,
        folder: Path,
        inline_limit: int,
        vault: Vault,
        database: SqliteArtifactStore,
    ) -> None:
        """Create the store. See ``ParquetValueStore``.

        :param database: Holds the messages.
        """
        super().__init__(folder, inline_limit, vault)
        self._database = database

    def put_message(self, digest: str, message: dict[str, Any]) -> str:
        """Store a message once and return its place."""
        name = self._vault.name(digest)
        self._database.write_message(name, message)
        return f"messages/{name}"

    def get_message(self, digest: str) -> dict[str, Any]:
        """Return a message. Older databases have them in files beside.

        :raises NotFoundError: If it was deleted.
        """
        found = self._database.read_message(self._vault.name(digest))
        return found if found is not None else super().get_message(digest)
