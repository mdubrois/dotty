"""Values stored apart from cook records."""

from __future__ import annotations

# system imports
from pathlib import Path
from typing import Any, Protocol

# local imports
from dotty.domain.messages import Json


class ValueStore(Protocol):
    """Large values, messages and vectors, stored once by digest."""

    inline_limit: int

    def put_message(self, digest: str, message: dict[str, Any]) -> str:
        """Store a message and return its path."""
        ...

    def get_message(self, digest: str) -> dict[str, Any]:
        """Return a message."""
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
