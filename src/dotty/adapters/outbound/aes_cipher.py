"""Encryption with AES-256-GCM."""

from __future__ import annotations

# system imports
import hashlib
import hmac
import os

# third-party imports
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

# local imports
from dotty.domain.errors import EncryptionError

_KEY_BYTES = 32
_NONCE_BYTES = 12


class AesGcmCipher:
    """Encrypts with AES-256-GCM, and a new random nonce each time."""

    def __init__(self, key: bytes) -> None:
        """Create a cipher. Nothing ever writes the key.

        :param key: 32 random bytes, for example from ``new_key``.
        :raises EncryptionError: If the key has another length.
        """
        if len(key) != _KEY_BYTES:
            raise EncryptionError(f"The key must be {_KEY_BYTES} bytes long.")

        def derive(purpose: bytes) -> bytes:
            kdf = HKDF(
                algorithm=hashes.SHA256(), length=_KEY_BYTES, salt=None, info=purpose
            )
            return kdf.derive(key)

        self._aes = AESGCM(derive(b"dotty/data"))
        self._name_key = derive(b"dotty/names")

    @staticmethod
    def new_key() -> bytes:
        """Return a random key."""
        return AESGCM.generate_key(bit_length=256)

    def encrypt(self, data: bytes, context: str) -> bytes:
        """Return a nonce, then the encrypted data."""
        nonce = os.urandom(_NONCE_BYTES)
        return nonce + self._aes.encrypt(nonce, data, context.encode())

    def decrypt(self, data: bytes, context: str) -> bytes:
        """Return the data in clear.

        :raises EncryptionError: If the key is wrong or the data was changed.
        """
        nonce, encrypted = data[:_NONCE_BYTES], data[_NONCE_BYTES:]
        try:
            return self._aes.decrypt(nonce, encrypted, context.encode())
        except (InvalidTag, ValueError) as error:
            raise EncryptionError("The key is wrong, or the data changed.") from error

    def fingerprint(self, text: str) -> str:
        """Return the HMAC-SHA-256 of a text."""
        return hmac.new(self._name_key, text.encode(), hashlib.sha256).hexdigest()
