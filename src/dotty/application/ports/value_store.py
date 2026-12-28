"""Values stored apart from cook records."""

from __future__ import annotations

# system imports
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Protocol

# local imports
from dotty.domain.messages import Json


class ValueStore(Protocol):
    """Large values, messages and vectors, stored once by digest.

    What is put can wait in memory until the artifact store writes the record or the
    run that refers to it, in the same transaction.
    """

    inline_limit: int

    def put_message(self, digest: str, message: dict[str, Any]) -> str:
        """Store a message and return its path."""
        ...

    def get_message(self, digest: str) -> dict[str, Any]:
        """Return a message."""
        ...

    def get_messages(self, digests: Sequence[str]) -> list[dict[str, Any]]:
        """Return several messages, in the same order."""
        ...

    def put_value(self, type_name: str, value: Json) -> dict[str, Any]:
        """Store a value and return its reference."""
        ...

    def get_value(self, reference: dict[str, Any]) -> Json:
        """Return the value of a reference."""
        ...

    def scratch_folder(self, cook_id: str) -> Path:
        """Return the folder for the files of one cook. A scheduler creates it."""
        ...

    def remove_scratch(self, cook_id: str) -> None:
        """Delete the folder of a cook, if it was created."""
        ...
