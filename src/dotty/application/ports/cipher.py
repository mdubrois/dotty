"""Encryption of what a cook writes to the disk."""

from __future__ import annotations

# system imports
from typing import Protocol


class Cipher(Protocol):
    """Encrypts the data of cook graphs, with a key that only it knows.

    Its methods are called from several threads at once.
    """

    def encrypt(self, data: bytes, context: str) -> bytes:
        """Return the data, encrypted and authenticated.

        :param data: What to encrypt.
        :param context: What the data is. Not secret, but the same text must be
            needed to decrypt, so that one file cannot replace another.
        """
        ...

    def decrypt(self, data: bytes, context: str) -> bytes:
        """Return what ``encrypt`` was given, or raise if anything was changed."""
        ...

    def fingerprint(self, text: str) -> str:
        """Return a keyed hash that can be a file name.

        The same text always gives the same hash, and nobody can check a guess
        of the text without the key.
        """
        ...
