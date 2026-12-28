"""Records, cache, runs and events of one cook graph in Postgres."""

from __future__ import annotations

# system imports
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

# local imports
from dotty.adapters.outbound.postgres.database import Database, Link
from dotty.adapters.outbound.postgres.lease import Lease
from dotty.adapters.outbound.postgres.values import (
    LARGE_VALUES,
    MESSAGES,
    PostgresValueStore,
)
from dotty.adapters.outbound.vault import Vault
from dotty.domain.cook_key import file_json
from dotty.domain.errors import EncryptionError
from dotty.domain.events import CookRecord, Event, RunRecord, parse_event

EVENT_INTERVAL = 0.5
SNAPSHOT_BYTES = 32_000_000
"""Records that a run keeps in memory. It reads the others when it needs them."""

GRAPH = "graph"
"""What the row of a cook graph holds, for the vault."""

# Another run replaces the token to take over. Locking the row makes it wait for the
# end of this statement, which is a transaction.
_HELD = """held AS (
    SELECT id FROM @cooks WHERE id = %(cook)s AND lease_token = %(token)s FOR SHARE
)"""
_SNAPSHOT = """
SELECT 'cache', c.cook_key, c.cook_id, CASE WHEN sum(octet_length(r.data)) OVER (
        ORDER BY octet_length(r.data), c.cook_key) <= %(limit)s THEN r.data END
    FROM @cache c JOIN @records r USING (cook, cook_id) WHERE cook = %(cook)s
UNION ALL SELECT 'started', cook_key, cook_id, NULL
    FROM @started WHERE cook = %(cook)s
UNION ALL SELECT 'insertions', cook_key, NULL, data
    FROM @insertions WHERE cook = %(cook)s
"""


def _upsert(table: str, key: str, keys: str, columns: str = "data") -> str:
    """Return the statement that adds or replaces one row, if the lease is held.

    :param keys: Placeholder of the key.
    :param columns: The other column, also the name of its placeholder.
    """
    return (
        f"INSERT INTO @{table} (cook, {key}, {columns}) "  # noqa: S608 (constants)
        f"SELECT id, %({keys})s, %({table})s FROM held "
        f"ON CONFLICT (cook, {key}) DO UPDATE SET {columns} = excluded.{columns}"
    )


_RECORD = _upsert("records", "cook_id", "cook_id")
_LOGS = _upsert("logs", "cook_id", "cook_id")
_CACHE = _upsert("cache", "cook_key", "cook_key", "cook_id")
_INSERTION = _upsert("insertions", "cook_key", "cook_key")
_RUN = _upsert("runs", "run_id", "run_id")
_CLEAR = (
    "DELETE FROM @started USING held WHERE cook = held.id AND cook_key = %(cook_key)s"
)
# If a lost connection delivers it late, after the end of the cook, it does nothing.
_STARTED = """
INSERT INTO @started (cook, cook_key, cook_id)
SELECT id, %(cook_key)s, %(cook_id)s FROM held WHERE NOT EXISTS (
    SELECT FROM @records WHERE cook = %(cook)s AND cook_id = %(cook_id)s)
ON CONFLICT (cook, cook_key) DO UPDATE SET cook_id = excluded.cook_id
"""
_EVENTS = """
INSERT INTO @events (cook, run_id, first_seq, last_seq, data)
SELECT id, %(run_id)s, %(first)s, %(last)s, %(events)s FROM held
ON CONFLICT DO NOTHING
"""
_GRAPH = """
UPDATE @cooks SET graph = %(graph)s, revision = %(revision)s
FROM held WHERE @cooks.id = held.id
"""


@dataclass
class _Snapshot:
    """What the cache held when the run began, and what the run added.

    Only this run can write, so it stays true.
    """

    cache: dict[str, str] = field(default_factory=dict)
    records: dict[str, bytes] = field(default_factory=dict)
    started: set[str] = field(default_factory=set)
    insertions: dict[str, bytes] = field(default_factory=dict)
    size: int = 0

    def add_record(self, cook_id: str, data: bytes) -> None:
        if self.size + len(data) <= SNAPSHOT_BYTES:
            self.records[cook_id] = data
            self.size += len(data)


class PostgresArtifactStore:
    """Data of one cook graph. One connection stays open while it is locked."""

    event_interval = EVENT_INTERVAL

    def __init__(
        self,
        database: Database,
        link: Link,
        cook: UUID,
        revision: int,
        vault: Vault,
        values: PostgresValueStore,
        lease_seconds: float,
    ) -> None:
        """Create the store, without connecting.

        :param link: Shared with ``values``.
        :param cook: Uid of the cook graph.
        :param revision: The one of the graph that was read.
        :param vault: Encrypts for this cook graph, or not.
        :param values: Its rows are written with the record that needs them.
        :param lease_seconds: How long the lock lasts after a crash.
        """
        self._link = link
        self._cook = cook
        self._revision = revision
        self._vault = vault
        self._values = values
        self._lease = Lease(database, cook, lease_seconds)
        self._snapshot: _Snapshot | None = None

    # Lock

    def lock(self, on_lost: Callable[[], None] | None = None) -> None:
        """Take the lock of the cook graph, and read its cache at once.

        :param on_lost: Called once, from any thread, if another run takes over.
        :raises CookLockedError: If another run holds it.
        :raises CookChangedError: If the graph changed since it was read.
        """
        self._link.keep()
        try:
            self._lease.take(self._link, self._revision, on_lost)
            self._snapshot = self._read_snapshot()
            self._values.begin()
        except BaseException:
            self.unlock()
            raise

    def _read_snapshot(self) -> _Snapshot:
        found = _Snapshot()
        values = {"cook": self._cook, "limit": SNAPSHOT_BYTES}
        for kind, key, cook_id, data in self._link.run(_SNAPSHOT, values):
            if kind == "started":
                found.started.add(key)
            elif kind == "insertions":
                found.insertions[key] = data
            else:
                found.cache[key] = cook_id
                if data is not None:
                    found.add_record(cook_id, data)
        return found

    def unlock(self) -> None:
        """Release the lock and close the connection."""
        self._snapshot = None
        self._values.end()
        self._lease.release(self._link)
        self._link.close()

    # Writing

    def _write(self, parts: Sequence[str], values: dict[str, Any]) -> None:
        """Execute statements and write the waiting values, in one transaction.

        :raises LeaseLostError: If the lock is not held. Nothing is written.
        """
        token = self._lease.token
        waiting = self._values.waiting()
        values = {**values, "cook": self._cook, "token": token}
        parts = list(parts)
        for table in (MESSAGES, LARGE_VALUES):
            rows = {
                name: data for (kind, name), data in waiting.items() if kind == table
            }
            if not rows:
                continue
            parts.append(
                f"INSERT INTO @{table} (cook, name, data) "  # noqa: S608 (constants)
                f"SELECT id, name, data FROM held, unnest(%({table}_names)s::text[], "
                f"%({table}_data)b::bytea[]) AS new (name, data) ON CONFLICT DO NOTHING"
            )
            values[f"{table}_names"] = list(rows)
            values[f"{table}_data"] = list(rows.values())
        steps = [f"step_{number} AS ({part})" for number, part in enumerate(parts)]
        # Only constants of this module are joined: data is always a parameter.
        statement = " ".join(
            ["WITH", ", ".join([_HELD, *steps]), "SELECT id FROM held"]
        )
        if not self._link.run(statement, values):
            raise self._lease.lose(token)
        self._values.written(waiting)

    def _seal(self, text: str, context: str) -> bytes:
        return self._vault.seal(text.encode("utf-8", "surrogatepass"), context)

    def _open(self, data: bytes, context: str) -> str:
        return self._vault.open(data, context).decode("utf-8", "surrogatepass")

    def write_graph(self, graph: dict[str, Any]) -> None:
        """Replace the cook graph."""
        data = self._seal(file_json(graph), GRAPH)
        revision = self._revision + 1
        self._write([_GRAPH], {"graph": data, "revision": revision})
        self._revision = revision

    def write_record(
        self,
        record: CookRecord,
        logs: Sequence[dict[str, Any]] = (),
        *,
        clear_started: bool = False,
    ) -> None:
        """Store the end of a cook, in one transaction and one round trip."""
        cook_id, key = record.cook_id, self._vault.name(record.cook_key)
        data = self._seal(record.model_dump_json(), f"records/{cook_id}")
        parts, values = [_RECORD], {"cook_id": cook_id, "records": data}
        if logs:
            parts.append(_LOGS)
            values["logs"] = self._seal(json.dumps(logs), f"logs/{cook_id}")
        cooked = record.status == "cooked"
        if cooked:
            parts.append(_CACHE)
            values |= {"cook_key": key, "cache": cook_id}
        if clear_started:
            parts.append(_CLEAR)
            values["cook_key"] = key
        self._write(parts, values)
        if (snapshot := self._snapshot) is None:
            return
        if cooked:
            snapshot.cache[key] = cook_id
            snapshot.add_record(cook_id, data)
        if clear_started:
            snapshot.started.discard(key)

    def mark_started(self, cook_key: str, cook_id: str) -> None:
        """Commit that an action is about to begin."""
        key = self._vault.name(cook_key)
        self._write([_STARTED], {"cook_key": key, "cook_id": cook_id})
        if self._snapshot is not None:
            self._snapshot.started.add(key)

    def write_insertion(self, cook_key: str, data: dict[str, Any]) -> None:
        """Store the node that a hook inserted."""
        key = self._vault.name(cook_key)
        sealed = self._seal(json.dumps(data), f"insertions/{key}")
        self._write([_INSERTION], {"cook_key": key, "insertions": sealed})
        if self._snapshot is not None:
            self._snapshot.insertions[key] = sealed

    def write_run(self, record: RunRecord) -> None:
        """Store the state of a run."""
        data = self._seal(record.model_dump_json(), f"runs/{record.run_id}")
        self._write([_RUN], {"run_id": record.run_id, "runs": data})

    def append_events(self, run_id: str, events: list[Event]) -> None:
        """Add events to a run, in one row."""
        first, last = events[0].seq, events[-1].seq
        text = f"[{','.join(event.model_dump_json() for event in events)}]"
        data = self._seal(text, f"events/{run_id}/{first}-{last}")
        values = {"run_id": run_id, "first": first, "last": last, "events": data}
        self._write([_EVENTS], values)

    # Reading

    def _read(self, query: str, **values: str | int) -> list[tuple[Any, ...]]:
        return self._link.run(query, {"cook": self._cook, **values})

    def read_record(self, cook_id: str) -> CookRecord | None:
        """Return a cook record, or None."""
        data = self._snapshot.records.get(cook_id) if self._snapshot else None
        if data is None:
            query = (
                "SELECT data FROM @records WHERE cook = %(cook)s AND cook_id = %(id)s"
            )
            rows = self._read(query, id=cook_id)
            if not rows:
                return None
            data = rows[0][0]
        return CookRecord.model_validate_json(self._open(data, f"records/{cook_id}"))

    def find_cached(self, cook_key: str) -> CookRecord | None:
        """Return the current result of a cook key, or None.

        :raises EncryptionError: If a row of the cache was changed by hand.
        """
        key = self._vault.name(cook_key)
        if self._snapshot is not None:
            cook_id = self._snapshot.cache.get(key)
        else:
            query = (
                "SELECT cook_id FROM @cache WHERE cook=%(cook)s AND cook_key=%(key)s"
            )
            rows = self._read(query, key=key)
            cook_id = rows[0][0] if rows else None
        record = self.read_record(cook_id) if cook_id else None
        if record is not None and record.cook_key != cook_key:
            raise EncryptionError(
                f"The cache of the cook graph {self._cook} was changed: a result is "
                "not that of its node."
            )
        return record

    def has_started(self, cook_key: str) -> bool:
        """Tell whether an action began and has no result."""
        key = self._vault.name(cook_key)
        if self._snapshot is not None:
            return key in self._snapshot.started
        query = "SELECT 1 FROM @started WHERE cook = %(cook)s AND cook_key = %(key)s"
        return bool(self._read(query, key=key))

    def read_insertion(self, cook_key: str) -> dict[str, Any] | None:
        """Return the node that a hook inserted, or None."""
        key = self._vault.name(cook_key)
        if self._snapshot is not None:
            data = self._snapshot.insertions.get(key)
        else:
            query = (
                "SELECT data FROM @insertions "
                "WHERE cook = %(cook)s AND cook_key = %(key)s"
            )
            rows = self._read(query, key=key)
            data = rows[0][0] if rows else None
        return json.loads(self._open(data, f"insertions/{key}")) if data else None

    def read_log(self, cook_id: str) -> list[dict[str, Any]]:
        """Return the logs of a cook."""
        query = "SELECT data FROM @logs WHERE cook = %(cook)s AND cook_id = %(id)s"
        rows = self._read(query, id=cook_id)
        return json.loads(self._open(rows[0][0], f"logs/{cook_id}")) if rows else []

    def _run(self, run_id: str, data: bytes) -> RunRecord:
        return RunRecord.model_validate_json(self._open(data, f"runs/{run_id}"))

    def read_run(self, run_id: str) -> RunRecord | None:
        """Return a run, or None."""
        query = "SELECT data FROM @runs WHERE cook = %(cook)s AND run_id = %(id)s"
        rows = self._read(query, id=run_id)
        return self._run(run_id, rows[0][0]) if rows else None

    def read_runs(self) -> list[RunRecord]:
        """Return every run, oldest first."""
        rows = self._read("SELECT run_id, data FROM @runs WHERE cook = %(cook)s")
        # No column has the time of a run: it would be readable.
        return sorted((self._run(*row) for row in rows), key=lambda run: run.started_at)

    def read_events(self, run_id: str, cursor: int) -> tuple[list[Event], int]:
        """Return the events after a sequence number."""
        rows = self._read(
            "SELECT first_seq, last_seq, data FROM @events WHERE cook = %(cook)s "
            "AND run_id = %(id)s AND last_seq > %(cursor)s ORDER BY first_seq",
            id=run_id,
            cursor=cursor,
        )
        events = [
            parse_event(item)
            for first, last, data in rows
            for item in json.loads(self._open(data, f"events/{run_id}/{first}-{last}"))
        ]
        found = [event for event in events if event.seq > cursor]
        return found, found[-1].seq if found else cursor
