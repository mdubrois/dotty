"""Text files of this computer, encrypted or not."""

from __future__ import annotations

# system imports
import asyncio
import base64
import binascii
from pathlib import Path

# local imports
from dotty.adapters.outbound.aes_cipher import AesGcmCipher
from dotty.adapters.outbound.files import write_bytes
from dotty.domain.errors import EncryptionError, NodeCookError
from dotty.domain.services import FileRequest, SaveFileRequest

MARK = b"dotty-file-1\n"
"""First bytes of an encrypted file."""
_CONTEXT = "dotty/file"


def _cipher(key: str) -> AesGcmCipher:
    try:
        return AesGcmCipher(base64.b64decode(key.strip(), validate=True))
    except (binascii.Error, ValueError, EncryptionError):
        # The original error could quote the key.
        raise NodeCookError(
            "The key must be 32 bytes in base64. Make one with: openssl rand -base64 32"
        ) from None


def _read(request: FileRequest) -> str:
    path = Path(request.path).expanduser()
    try:
        data = path.read_bytes()
    except OSError as error:
        raise NodeCookError(
            f"Cannot read {path.absolute()}: {error.strerror}."
        ) from error
    if request.key is None:
        if data.startswith(MARK):
            raise NodeCookError(f"{path} is encrypted. Turn on decrypt.")
    elif not data.startswith(MARK):
        raise NodeCookError(f"{path} was not encrypted by save-file: do not decrypt.")
    else:
        try:
            data = _cipher(request.key).decrypt(data[len(MARK) :], _CONTEXT)
        except EncryptionError as error:
            raise NodeCookError(f"Cannot decrypt {path}: {error}") from error
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise NodeCookError(f"{path} is not a text file in UTF-8.") from error


def _save(request: SaveFileRequest) -> str:
    path = Path(request.path).expanduser()
    if not path.name:
        raise NodeCookError("Give the path of a file to write.")
    data = request.text.encode("utf-8", "surrogatepass")
    if request.key is not None:
        data = MARK + _cipher(request.key).encrypt(data, _CONTEXT)
    try:
        # A link keeps pointing to the file, which is the one replaced.
        path = path.resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        write_bytes(path, data)
    except OSError as error:
        raise NodeCookError(f"Cannot write {path}: {error.strerror}.") from error
    return str(path)


class LocalFiles:
    """Reads and writes files. Relative paths start at the working folder."""

    async def read(self, request: FileRequest) -> str:
        """Return the text of a file, decrypted if there is a key.

        :raises NodeCookError: If it cannot be read or decrypted.
        """
        return await asyncio.to_thread(_read, request)

    async def save(self, request: SaveFileRequest) -> str:
        """Write a file, making its folder if needed, and return its full path.

        :raises NodeCookError: If it cannot be written.
        """
        return await asyncio.to_thread(_save, request)
