"""Atomic file writes, and locks."""

from __future__ import annotations

# system imports
import fcntl
import os
import uuid
from pathlib import Path

# local imports
from dotty.domain.errors import CookLockedError


def write_bytes(path: Path, data: bytes, *, durable: bool = False) -> None:
    """Write a file so that readers see all of it or nothing.

    A file that is replaced keeps its permissions.

    :param path: Its folder must exist.
    :param data: The contents.
    :param durable: Also wait until it is on the disk.
    """
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("wb") as file:
            if path.exists():
                # Before the data, which others may not be allowed to read.
                temporary.chmod(path.stat().st_mode & 0o777)
            file.write(data)
            if durable:
                file.flush()
                os.fsync(file.fileno())
        temporary.replace(path)
        if durable:
            folder = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(folder)
            finally:
                os.close(folder)
    finally:
        temporary.unlink(missing_ok=True)


class FileLock:
    """A lock that the system releases if the process dies."""

    def __init__(self, path: Path) -> None:
        """Create the lock, not taken yet."""
        self._path = path
        self._file: int | None = None

    def lock(self) -> None:
        """Take the lock.

        :raises CookLockedError: If it is taken.
        """
        file = os.open(self._path, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            os.close(file)
            raise CookLockedError(
                f"Another run is using {self._path.parent}. Wait for it, or cancel it."
            ) from error
        self._file = file

    def unlock(self) -> None:
        """Release the lock."""
        if self._file is not None:
            os.close(self._file)
            self._file = None
