"""Cook files, each with its data beside it."""

from __future__ import annotations

# system imports
import json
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
from dotty.adapters.outbound.vault import MARK, Vault
from dotty.application.ports.artifact_store import CookData
from dotty.application.ports.cipher import Cipher
from dotty.domain.cook_key import file_json
from dotty.domain.errors import EncryptionError, GraphValidationError, NotFoundError

COOK_FILE = "This cook file"
"""What a cook file is, for the vault. It has no name: it can be moved."""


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
        self, folder: Path, stem: str, time: datetime, graph: dict[str, Any]
    ) -> Path:
        """Write a new cook file under a name that is not taken."""
        folder.mkdir(parents=True, exist_ok=True)
        stem = "".join(c if c.isalnum() or c in "-_." else "_" for c in stem)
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

    def save(self, path: Path, graph: dict[str, Any]) -> None:
        """Replace a graph file atomically."""
        self._vault.write_json(path, graph, COOK_FILE)

    def read(self, path: Path) -> dict[str, Any]:
        """Read a graph file. A design graph is never encrypted.

        :raises NotFoundError: If it does not exist.
        :raises EncryptionError: If a cook file needs a cipher, or another one,
            or is not encrypted although there is a cipher.
        :raises GraphValidationError: If it is not a JSON object.
        """
        try:
            content = path.read_bytes()
            sealed = content.startswith(MARK)
            if sealed:
                content = self._vault.open(content, COOK_FILE)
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
        if self.encrypted and not sealed and data.get("cook"):
            raise EncryptionError(
                f"{path} was cooked without a cipher. Resume it without one, or "
                "cook its design graph again with the cipher."
            )
        return data

    def list_files(self, folder: Path) -> list[Path]:
        """Return the graph files of a folder."""
        return sorted(folder.glob("*.json"))

    def open_data(self, path: Path) -> CookData:
        """Open the data of a cook file, creating its folder."""
        folder = path.with_suffix("")
        new = not folder.exists()
        folder.mkdir(exist_ok=True)
        if (folder / DATABASE).exists() or (new and self._sqlite):
            database = SqliteArtifactStore(folder, self._vault)
            values = SqliteValueStore(folder, self._inline_limit, self._vault, database)
            return CookData(database, values)
        return CookData(
            FilesystemArtifactStore(folder, self._vault),
            ParquetValueStore(folder, self._inline_limit, self._vault),
        )
