"""Messages and large values in Postgres."""

from __future__ import annotations

# system imports
import json
import shutil
import tempfile
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from uuid import UUID

# local imports
from dotty.adapters.outbound.postgres.database import Link
from dotty.adapters.outbound.value_store import pack, unpack
from dotty.adapters.outbound.vault import Vault
from dotty.domain.cook_key import digest_bytes
from dotty.domain.errors import NotFoundError
from dotty.domain.messages import Json

MESSAGES = "messages"
LARGE_VALUES = "large_values"
MESSAGE_BYTES = 32_000_000
"""Messages that a run keeps in memory. It reads the others when it needs them."""
_ALL_MESSAGES = """
SELECT name, data FROM (
    SELECT name, data, sum(octet_length(data)) OVER (ORDER BY name) AS total
    FROM @messages WHERE cook = %(cook)s
) AS sized WHERE total <= %(limit)s
"""


class PostgresValueStore:
    """Values of one cook graph.

    What is put waits in memory, until the artifact store writes it in the same
    transaction as the record that refers to it.
    """

    def __init__(self, link: Link, cook: UUID, inline_limit: int, vault: Vault) -> None:
        """Create the store.

        :param link: Shared with the artifact store.
        :param cook: Uid of the cook graph.
        :param inline_limit: Largest JSON size kept in cook records.
        :param vault: Encrypts for this cook graph, or not.
        """
        self.inline_limit = inline_limit
        self._link = link
        self._cook = cook
        self._vault = vault
        self._mutex = threading.Lock()
        self._waiting: dict[tuple[str, str], bytes] = {}
        self._stored: set[tuple[str, str]] = set()
        self._known: dict[str, bytes] | None = None
        """Messages read at once, during a run that needed one."""
        self._running = False

    def begin(self) -> None:
        """Expect many reads: a run begins."""
        self._running = True

    def end(self) -> None:
        """Forget what was read for a run."""
        self._running, self._known = False, None

    def _known_messages(self) -> dict[str, bytes]:
        """Return the messages of the cook graph, read in one query.

        A history grows at each step, so asking for each one would repeat them.
        """
        # The run can end in another thread meanwhile.
        known = self._known
        if not self._running:
            return {}
        if known is None:
            values = {"cook": self._cook, "limit": MESSAGE_BYTES}
            rows = self._link.run(_ALL_MESSAGES, values)
            known = {
                name: self._vault.open(data, f"{MESSAGES}/{name}")
                for name, data in rows
            }
            if self._running:
                self._known = known
        return known

    def _put(self, table: str, name: str, data: bytes) -> None:
        with self._mutex:
            if (table, name) not in self._stored:
                self._waiting[table, name] = data

    def waiting(self) -> dict[tuple[str, str], bytes]:
        """Return the sealed rows to write, by table and name."""
        with self._mutex:
            rows = dict(self._waiting)
        return {
            (table, name): self._vault.seal(data, f"{table}/{name}")
            for (table, name), data in rows.items()
        }

    def written(self, rows: dict[tuple[str, str], bytes]) -> None:
        """Note that rows are committed."""
        with self._mutex:
            self._stored |= rows.keys()
            for table, name in rows:
                data = self._waiting.pop((table, name), None)
                if table == MESSAGES and self._known is not None and data is not None:
                    self._known[name] = data

    def _get(self, table: str, names: Sequence[str]) -> dict[str, bytes]:
        """Return the rows with some names, in one query."""
        with self._mutex:
            found = {
                name: self._waiting[table, name]
                for name in names
                if (table, name) in self._waiting
            }
        if table == MESSAGES and any(name not in found for name in names):
            known = self._known_messages()
            found |= {name: known[name] for name in names if name in known}
        missing = [name for name in dict.fromkeys(names) if name not in found]
        if missing:
            rows = self._link.run(
                f"SELECT name, data FROM @{table} "  # noqa: S608 (a constant)
                "WHERE cook = %(cook)s AND name = ANY(%(names)s)",
                {"cook": self._cook, "names": missing},
            )
            for name, data in rows:
                found[name] = self._vault.open(data, f"{table}/{name}")
            with self._mutex:
                self._stored |= {(table, name) for name, _ in rows}
        return found

    def put_message(self, digest: str, message: dict[str, Any]) -> str:
        """Keep a message for the next write, and return its place."""
        name = self._vault.name(digest)
        self._put(MESSAGES, name, json.dumps(message).encode())
        return f"messages/{name}"

    def get_message(self, digest: str) -> dict[str, Any]:
        """Return a message.

        :raises NotFoundError: If it was deleted.
        """
        return self.get_messages([digest])[0]

    def get_messages(self, digests: Sequence[str]) -> list[dict[str, Any]]:
        """Return several messages, in the same order, with one query.

        :raises NotFoundError: If one was deleted.
        """
        names = [self._vault.name(digest) for digest in digests]
        found = self._get(MESSAGES, names)
        for digest, name in zip(digests, names, strict=True):
            if name not in found:
                raise NotFoundError(
                    f"Message {digest} is missing from the cook graph {self._cook}. "
                    "Recook the node that wrote it."
                )
        return [json.loads(found[name]) for name in names]

    def put_value(self, type_name: str, value: Json) -> dict[str, Any]:
        """Keep a value for the next write, and return its reference."""
        data, count = pack(type_name, value)
        key = digest_bytes(data)
        name = self._vault.name(key)
        self._put(LARGE_VALUES, name, data)
        reference = f"values/{name}"
        return {"$ref": reference, "digest": key, "type": type_name, "count": count}

    def get_value(self, reference: dict[str, Any]) -> Json:
        """Return the value of a reference.

        :raises NotFoundError: If it was deleted.
        """
        name = self._vault.name(reference["digest"])
        found = self._get(LARGE_VALUES, [name])
        if name not in found:
            raise NotFoundError(
                f"A value is missing from the cook graph {self._cook}. Recook the "
                "node that wrote it."
            )
        return unpack(found[name])

    def scratch_folder(self, cook_id: str) -> Path:
        """Return a temporary folder for the files of one cook, not created yet."""
        return Path(tempfile.gettempdir()).absolute() / f"dotty-{cook_id}"

    def remove_scratch(self, cook_id: str) -> None:
        """Delete the folder of a cook, if it was created."""
        shutil.rmtree(self.scratch_folder(cook_id), ignore_errors=True)
