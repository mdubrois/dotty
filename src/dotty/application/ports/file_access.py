"""Text files that nodes read and write."""

from __future__ import annotations

# system imports
from typing import Protocol

# local imports
from dotty.domain.services import FileRequest, SaveFileRequest


class FileAccess(Protocol):
    """Reads and writes text files, encrypted or not."""

    async def read(self, request: FileRequest) -> str:
        """Return the text of a file, decrypted if there is a key.

        :raises NodeCookError: If it cannot be read or decrypted.
        """
        ...

    async def save(self, request: SaveFileRequest) -> str:
        """Write a file, encrypted if there is a key, and return its full path.

        :raises NodeCookError: If it cannot be written.
        """
        ...
