"""What stands between the stores and the disk: encryption, or nothing."""

from __future__ import annotations

# system imports
import base64
import json
from pathlib import Path

# local imports
from dotty.adapters.outbound.files import write_bytes
from dotty.application.ports.cipher import Cipher
from dotty.domain.cook_key import file_json
from dotty.domain.errors import EncryptionError
from dotty.domain.messages import Json

MARK = b"dotty-encrypted-1\n"
"""Start of every encrypted file. No JSON or Parquet file starts like this."""
LINE_MARK = "encrypted-1:"
"""Start of every encrypted line. No JSON text or cook id starts like this."""
COOK_FILE = "This cook file"
"""What a cook file is, for the vault. It has no name: it can be moved."""


class Vault:
    """Encrypts what is written, if there is a cipher."""

    def __init__(self, cipher: Cipher | None = None, scope: str = "") -> None:
        """Create the vault.

        :param cipher: Encrypts everything, or None to leave it readable.
        :param scope: Where cook graphs share tables, the uid of this one. It is
            part of every context and name, so that nothing can move to another.
        """
        self._cipher = cipher
        self._scope = f"{scope}/" if scope else ""

    def scoped(self, scope: str) -> Vault:
        """Return a vault with the same cipher, for one cook graph."""
        return Vault(self._cipher, scope)

    @property
    def encrypted(self) -> bool:
        """Whether there is a cipher."""
        return self._cipher is not None

    def name(self, text: str) -> str:
        """Return a name that tells nothing of a digest, if there is a cipher.

        The digest of a short text would let anyone check a guess of it.
        """
        return self._cipher.fingerprint(self._scope + text) if self._cipher else text

    def seal(self, data: bytes, context: str) -> bytes:
        """Return what to write.

        :param data: The data in clear.
        :param context: What it is. The same is needed to open it.
        """
        if self._cipher is None:
            return data
        return MARK + self._cipher.encrypt(data, self._scope + context)

    def open(self, data: bytes, context: str) -> bytes:
        """Return the data in clear.

        :raises EncryptionError: If it cannot be decrypted, or if it is not
            encrypted and should be.
        """
        if data.startswith(MARK):
            return self._decrypt(data[len(MARK) :], context)
        self._check_plain(context)
        return data

    def seal_line(self, text: str, context: str) -> str:
        """Return a text to write on one line, or in a database."""
        if self._cipher is None:
            return text
        data = self._cipher.encrypt(
            text.encode("utf-8", "surrogatepass"), self._scope + context
        )
        return LINE_MARK + base64.b64encode(data).decode()

    def open_line(self, line: str, context: str) -> str:
        """Return the text that ``seal_line`` was given.

        :raises EncryptionError: As ``open``.
        """
        if line.startswith(LINE_MARK):
            data = self._decrypt(base64.b64decode(line[len(LINE_MARK) :]), context)
            return data.decode("utf-8", "surrogatepass")
        self._check_plain(context)
        return line

    def _check_plain(self, context: str) -> None:
        if self._cipher is not None:
            raise EncryptionError(
                f"{context} is not encrypted, but a cipher was given. It was not "
                "written with this cipher, so it is not trusted."
            )

    def _decrypt(self, data: bytes, context: str) -> bytes:
        if self._cipher is None:
            raise EncryptionError(
                f"{context} is encrypted. Give the cipher that wrote it."
            )
        try:
            return self._cipher.decrypt(data, self._scope + context)
        except Exception as error:
            raise EncryptionError(
                f"Cannot decrypt {context}: the cipher is not the one that wrote "
                "it, or the data was changed."
            ) from error

    def write_json(
        self, path: Path, value: Json, context: str, *, durable: bool = False
    ) -> None:
        """Write a JSON file atomically."""
        data = file_json(value).encode("utf-8", "surrogatepass")
        write_bytes(path, self.seal(data, context), durable=durable)

    def read_json(self, path: Path, context: str) -> Json:
        """Read a JSON file, or return None if it does not exist."""
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            return None
        return json.loads(self.open(data, context).decode("utf-8", "surrogatepass"))
