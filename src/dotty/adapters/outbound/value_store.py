"""Messages as JSON files, and large values as Parquet files."""

from __future__ import annotations

# system imports
import io
import json
import shutil
from collections.abc import Sequence
from pathlib import Path
from typing import Any

# third-party imports
import pyarrow as pa
import pyarrow.parquet as pq

# local imports
from dotty.adapters.outbound.files import write_bytes
from dotty.adapters.outbound.vault import Vault
from dotty.domain.cook_key import digest_bytes
from dotty.domain.errors import NotFoundError
from dotty.domain.messages import Json

DEFAULT_INLINE_LIMIT = 1_000_000
_NATIVE = {str: pa.string(), int: pa.int64(), float: pa.float64(), bool: pa.bool_()}


def _table(type_name: str, value: Json) -> tuple[pa.Table, int]:
    """Return a value as a table, and its number of elements."""
    rows = value if isinstance(value, list) else [value]
    if type_name == "vector":
        rows = [value]
    if type_name in ("vector", "list[vector]"):
        sizes = {len(row) for row in rows}
        if len(sizes) == 1 and 0 not in sizes:
            kind = pa.list_(pa.float32(), sizes.pop())
            return pa.table({"value": pa.array(rows, kind)}), len(rows)
    kinds = {type(row) for row in rows}
    if len(kinds) == 1 and (native := _NATIVE.get(kinds.pop())):
        try:
            return pa.table({"value": pa.array(rows, native)}), len(rows)
        except pa.ArrowInvalid, OverflowError, UnicodeEncodeError:
            pass  # Too large an integer, or a lone surrogate: use JSON.
    texts = [json.dumps(row) for row in rows]
    return pa.table({"json": pa.array(texts, pa.string())}), len(rows)


def pack(type_name: str, value: Json) -> tuple[bytes, int]:
    """Return a value as a Parquet file, and its number of elements."""
    table, count = _table(type_name, value)
    table = table.replace_schema_metadata(
        {"list": json.dumps(isinstance(value, list) and type_name != "vector")}
    )
    buffer = io.BytesIO()
    pq.write_table(table, buffer)
    return buffer.getvalue(), count


def unpack(data: bytes) -> Json:
    """Return the value that ``pack`` was given."""
    table = pq.read_table(io.BytesIO(data))
    if "json" in table.column_names:
        rows = [json.loads(text) for text in table["json"].to_pylist()]
    else:
        rows = table["value"].to_pylist()
    metadata = table.schema.metadata or {}
    return rows if json.loads(metadata[b"list"]) else rows[0]


class ParquetValueStore:
    """Values of one cook graph, in its data folder."""

    def __init__(
        self,
        folder: Path,
        inline_limit: int = DEFAULT_INLINE_LIMIT,
        vault: Vault | None = None,
    ) -> None:
        """Create the store.

        :param folder: Data folder of the cook graph.
        :param inline_limit: Largest JSON size kept in cook records.
        :param vault: Encrypts the files; default none does.
        """
        self._vault = vault or Vault()
        self.inline_limit = inline_limit
        self._folder = folder

    def put_message(self, digest: str, message: dict[str, Any]) -> str:
        """Store a message once and return its path."""
        relative = f"messages/{self._vault.name(digest)}.json"
        path = self._folder / relative
        if not path.exists():
            path.parent.mkdir(exist_ok=True)
            self._vault.write_json(path, message, relative)
        return relative

    def get_message(self, digest: str) -> dict[str, Any]:
        """Return a message.

        :raises NotFoundError: If its file was deleted.
        """
        relative = f"messages/{self._vault.name(digest)}.json"
        message = self._vault.read_json(self._folder / relative, relative)
        if message is None:
            raise NotFoundError(
                f"Message {digest} is missing from {self._folder}. Recook the "
                "node that wrote it."
            )
        return message

    def get_messages(self, digests: Sequence[str]) -> list[dict[str, Any]]:
        """Return several messages, in the same order."""
        return [self.get_message(digest) for digest in digests]

    def put_value(self, type_name: str, value: Json) -> dict[str, Any]:
        """Store a value in a Parquet file and return its reference."""
        data, count = pack(type_name, value)
        key = digest_bytes(data)
        relative = f"values/{self._vault.name(key)}.parquet"
        path = self._folder / relative
        if not path.exists():
            path.parent.mkdir(exist_ok=True)
            write_bytes(path, self._vault.seal(data, relative))
        return {"$ref": relative, "digest": key, "type": type_name, "count": count}

    def get_value(self, reference: dict[str, Any]) -> Json:
        """Return the value of a reference.

        :raises NotFoundError: If its file was deleted.
        """
        relative = f"values/{self._vault.name(reference['digest'])}.parquet"
        path = self._folder / relative
        if not path.exists():
            raise NotFoundError(f"{path} is missing. Recook the node that wrote it.")
        return unpack(self._vault.open(path.read_bytes(), relative))

    def scratch_folder(self, cook_id: str) -> Path:
        """Return the folder for the files of one cook, not created yet."""
        return (self._folder / "scratch" / cook_id).absolute()

    def remove_scratch(self, cook_id: str) -> None:
        """Delete the folder of a cook, if it was created."""
        shutil.rmtree(self.scratch_folder(cook_id), ignore_errors=True)
