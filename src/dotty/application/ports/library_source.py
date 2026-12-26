"""Where node types come from."""

from __future__ import annotations

# system imports
from collections.abc import Iterable
from typing import Protocol

# local imports
from dotty.application.registry import NodeType


class LibrarySource(Protocol):
    """Discovers node types."""

    def load(self) -> Iterable[NodeType]:
        """Load every node type.

        :raises LibraryError: If a library is invalid.
        """
        ...
