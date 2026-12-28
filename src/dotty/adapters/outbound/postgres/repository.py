"""Cook graphs in Postgres, found by their uid."""

from __future__ import annotations

# system imports
import json
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID

# local imports
from dotty.adapters.outbound.cook_repository import read_graph_file
from dotty.adapters.outbound.postgres.artifacts import GRAPH, PostgresArtifactStore
from dotty.adapters.outbound.postgres.database import Database, Link
from dotty.adapters.outbound.postgres.values import PostgresValueStore
from dotty.adapters.outbound.vault import Vault
from dotty.application.ports.artifact_store import (
    CookData,
    CookRef,
    StoredCook,
    no_cook,
)
from dotty.application.ports.cipher import Cipher
from dotty.domain.cook_key import file_json
from dotty.domain.errors import DottyError, GraphValidationError

_CREATE = """
INSERT INTO @cooks (id, owner, graph) VALUES (%(cook)s, %(owner)s, %(graph)s)
ON CONFLICT DO NOTHING
"""
_READ = """
SELECT graph, revision FROM @cooks
WHERE id = %(cook)s AND owner IS NOT DISTINCT FROM %(owner)s::text
"""
_DELETE = """
DELETE FROM @cooks
WHERE id = %(cook)s AND owner IS NOT DISTINCT FROM %(owner)s::text RETURNING 1
"""
_DELETE_ALL = "DELETE FROM @cooks WHERE owner = %(owner)s RETURNING 1"


def _check_owner(owner: str | None) -> None:
    if owner is not None and (not owner or "\0" in owner):
        raise DottyError("The owner of a cook graph cannot be an empty text.")


class PostgresCookRepository:
    """Cook graphs in a database. Design graphs are still read from files."""

    def __init__(
        self,
        database: Database,
        *,
        inline_limit: int,
        lease_seconds: float,
        cipher: Cipher | None = None,
    ) -> None:
        """Create the repository, without connecting.

        :param inline_limit: Largest JSON size kept in cook records.
        :param lease_seconds: How long a lock lasts after a crash.
        :param cipher: Encrypts cook graphs and their data.
        """
        self._database = database
        self._inline_limit = inline_limit
        self._lease_seconds = lease_seconds
        self._cipher = cipher
        self._vault = Vault(cipher)

    @property
    def encrypted(self) -> bool:
        """Whether cook graphs and their data are encrypted."""
        return self._vault.encrypted

    def with_cipher(self, cipher: Cipher) -> PostgresCookRepository:
        """Return the same repository, encrypting with a cipher."""
        return PostgresCookRepository(
            self._database,
            inline_limit=self._inline_limit,
            lease_seconds=self._lease_seconds,
            cipher=cipher,
        )

    def _uid(self, ref: CookRef) -> UUID:
        if isinstance(ref, UUID):
            return ref
        raise no_cook(ref)

    def create(
        self,
        graph: dict[str, Any],
        *,
        name: str,
        time: datetime,
        folder: Path,
        owner: str | None = None,
    ) -> CookRef:
        """Store a new cook graph. Its name and time are only in the graph."""
        _check_owner(owner)
        cook = UUID(graph["uid"])
        vault = self._vault.scoped(str(cook))
        data = vault.seal(file_json(graph).encode("utf-8", "surrogatepass"), GRAPH)
        values = {"cook": cook, "owner": owner, "graph": data}
        Link(self._database).run(_CREATE, values)
        return cook

    def read(self, ref: CookRef, *, owner: str | None = None) -> StoredCook:
        """Read a cook graph, or the file of a design graph.

        :raises NotFoundError: If it does not exist, or has another owner.
        :raises GraphValidationError: If it is a cook file.
        """
        if isinstance(ref, Path):
            data = read_graph_file(ref, Vault())
            if data.get("cook"):
                raise GraphValidationError(
                    [f"graph: {ref} is a cook file; it needs an engine with files"]
                )
            return StoredCook(data)
        _check_owner(owner)
        rows = Link(self._database).run(_READ, {"cook": ref, "owner": owner})
        if not rows:
            raise no_cook(ref)
        sealed, revision = rows[0]
        text = self._vault.scoped(str(ref)).open(sealed, GRAPH)
        return StoredCook(json.loads(text), revision)

    def find(self, uid: str, folder: Path) -> CookRef:
        """Return the uid. Reading it tells whether it exists."""
        return UUID(uid)

    def list_cooks(self, folder: Path) -> Iterator[tuple[CookRef, dict[str, Any]]]:
        """Refuse: it would show the cook graphs of every owner.

        :raises DottyError: Always.
        """
        raise DottyError(
            "The Postgres store does not list cook graphs. Keep their cook_uid."
        )

    def open_data(self, ref: CookRef, revision: int = 0) -> CookData:
        """Open the data of a cook graph, without connecting."""
        cook = self._uid(ref)
        link, vault = Link(self._database), self._vault.scoped(str(cook))
        values = PostgresValueStore(link, cook, self._inline_limit, vault)
        artifacts = PostgresArtifactStore(
            self._database, link, cook, revision, vault, values, self._lease_seconds
        )
        return CookData(artifacts, values)

    def delete(self, ref: CookRef, *, owner: str | None = None) -> None:
        """Delete a cook graph and all its data, even while a run cooks it.

        :raises NotFoundError: If it does not exist, or has another owner.
        """
        _check_owner(owner)
        values = {"cook": self._uid(ref), "owner": owner}
        if not Link(self._database).run(_DELETE, values, repeat=False):
            raise no_cook(ref)

    def delete_all(self, *, owner: str) -> int:
        """Delete the cook graphs of an owner, and return how many there were."""
        _check_owner(owner)
        rows = Link(self._database).run(_DELETE_ALL, {"owner": owner}, repeat=False)
        return len(rows)
