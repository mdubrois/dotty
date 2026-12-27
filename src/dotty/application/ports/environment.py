"""Environment variables of the host."""

from __future__ import annotations

# system imports
from typing import Protocol


class Environment(Protocol):
    """Reads environment variables."""

    def get(self, name: str) -> str | None:
        """Return a variable, or None if it is not set."""
        ...
