"""Cook files, each with its data beside it."""

from __future__ import annotations

# system imports
import json
import logging
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

# local imports
from dotty.adapters.outbound.filesystem_store import FilesystemArtifactStore
from dotty.adapters.outbound.sqlite_store import (
    DATABASE,
    SqliteArtifactStore,
    SqliteValueStore,
)
from dotty.adapters.outbound.value_store import ParquetValueStore
from dotty.adapters.outbound.vault import COOK_FILE, MARK, Vault
from dotty.application.ports.artifact_store import CookData, CookRef, StoredCook
from dotty.application.ports.cipher import Cipher
from dotty.domain.cook_key import file_json
from dotty.domain.errors import (
    DottyError,
    EncryptionError,
    GraphValidationError,
    NotFoundError,
)

_logger = logging.getLogger(__name__)


def read_graph_file(path: Path, vault: Vault) -> dict[str, Any]:
    """Read a graph file. A design graph is never encrypted.

    :raises NotFoundError: If it does not exist.
    :raises EncryptionError: If a cook file needs a cipher, or another one, or is
        not encrypted although there is a cipher.
    :raises GraphValidationError: If it is not a JSON object.
    """
    try:
        content = path.read_bytes()
        sealed = content.startswith(MARK)
        if sealed:
            content = vault.open(content, COOK_FILE)
        data = json.loads(content.decode())
    except (FileNotFoundError, IsADirectoryError) as error:
        raise NotFoundError(f"There is no graph file {path}.") from error
    except EncryptionError as error:
        raise EncryptionError(f"{path}: {error}") from error
    except (ValueError, RecursionError) as error:
        raise GraphValidationError(
            [f"graph: {path} is not valid JSON: {error}"]
        ) from error
    if not isinstance(data, dict):
        raise GraphValidationError([f"graph: {path} is not an object"])
    if vault.encrypted and not sealed and data.get("cook"):
        raise EncryptionError(
            f"{path} was cooked without a cipher. Resume it without one, or "
            "cook its design graph again with the cipher."
        )
    return data


def _refuse_owner(owner: str | None) -> None:
    if owner is not None:
        raise DottyError(
            "Cook files have no owner. Use the Postgres store, or a cook folder for "
            "each owner."
        )


def _path(ref: CookRef) -> Path:
    if not isinstance(ref, Path):
        raise NotFoundError(f"There is no cook graph {ref}.")
    return ref


class FileCookRepository:
    """Cook files, each with its data folder beside it."""

    def __init__(
        self, *, sqlite: bool, inline_limit: int, cipher: Cipher | None = None
    ) -> None:
        """Create the repository.

        :param sqlite: Store the data of new cook graphs with SQLite. An
            existing one keeps the store it was created with.
        :param inline_limit: Largest JSON size kept in cook records.
        :param cipher: Encrypts cook files and their data.
        """
        self._sqlite = sqlite
        self._inline_limit = inline_limit
        self._vault = Vault(cipher)

    @property
    def encrypted(self) -> bool:
        """Whether cook files and their data are encrypted."""
        return self._vault.encrypted

    def with_cipher(self, cipher: Cipher) -> FileCookRepository:
        """Return the same repository, encrypting with a cipher."""
        return FileCookRepository(
            sqlite=self._sqlite, inline_limit=self._inline_limit, cipher=cipher
        )

    def create(
        self,
        graph: dict[str, Any],
        *,
        name: str,
        time: datetime,
        folder: Path,
        owner: str | None = None,
    ) -> CookRef:
        """Write a new cook file under a name that is not taken.

        :raises DottyError: If an owner is given.
        """
        _refuse_owner(owner)
        folder.mkdir(parents=True, exist_ok=True)
        stem = "".join(c if c.isalnum() or c in "-_." else "_" for c in name)
        base = f"{stem}-cook-{time.strftime('%Y-%m-%d-%H-%M-%S')}"
        data = self._vault.seal(file_json(graph).encode(), COOK_FILE)
        number = 1
        while True:
            suffix = f"-{number}" if number > 1 else ""
            path = folder / f"{base}{suffix}.json"
            try:
                with path.open("xb") as file:
                    file.write(data)
            except FileExistsError:
                number += 1
                continue
            return path

    def read(self, ref: CookRef, *, owner: str | None = None) -> StoredCook:
        """Read a cook file or a design file. See ``read_graph_file``."""
        _refuse_owner(owner)
        return StoredCook(read_graph_file(_path(ref), self._vault))

    def find(self, uid: str, folder: Path) -> CookRef:
        """Return the cook file whose graph has a uid.

        :raises NotFoundError: If there is none in the folder.
        """
        for ref, graph in self.list_cooks(folder):
            if graph["uid"] == uid:
                return ref
        raise NotFoundError(f"There is no cook graph {uid!r}.")

    def list_cooks(self, folder: Path) -> Iterator[tuple[CookRef, dict[str, Any]]]:
        """Yield the cook files of a folder that can be read, with their graph."""
        for path in sorted(folder.glob("*.json")):
            try:
                graph = read_graph_file(path, self._vault)
            except EncryptionError:
                _logger.warning("Ignoring %s: it needs another cipher", path)
                continue
            except DottyError:
                _logger.warning("Ignoring %s: not a graph file", path)
                continue
            if graph.get("uid") and isinstance(graph.get("cook"), dict):
                yield path, graph

    def delete(self, ref: CookRef, *, owner: str | None = None) -> None:
        """Refuse: the user deletes files.

        :raises DottyError: Always.
        """
        raise DottyError(
            f"Delete {ref} and the folder of the same name yourself: only the "
            "Postgres store deletes cook graphs."
        )

    def delete_all(self, *, owner: str) -> int:
        """Refuse: files have no owner.

        :raises DottyError: Always.
        """
        _refuse_owner(owner)
        return 0

    def open_data(self, ref: CookRef, revision: int = 0) -> CookData:
        """Open the data of a cook file, creating its folder."""
        path = _path(ref)
        folder = path.with_suffix("")
        new = not folder.exists()
        folder.mkdir(exist_ok=True)
        if (folder / DATABASE).exists() or (new and self._sqlite):
            database = SqliteArtifactStore(path, self._vault)
            values = SqliteValueStore(folder, self._inline_limit, self._vault, database)
            return CookData(database, values)
        return CookData(
            FilesystemArtifactStore(path, self._vault),
            ParquetValueStore(folder, self._inline_limit, self._vault),
        )
