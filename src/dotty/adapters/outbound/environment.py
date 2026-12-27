"""Environment variables of this process."""

from __future__ import annotations

# system imports
import os


class OsEnvironment:
    """Reads ``os.environ``."""

    def get(self, name: str) -> str | None:
        """Return a variable, or None if it is not set."""
        return os.environ.get(name)
