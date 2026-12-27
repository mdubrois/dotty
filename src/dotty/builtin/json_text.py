"""JSON as people write it in files and web servers send it."""

from __future__ import annotations

# system imports
import json
from typing import NoReturn

# third-party imports
from pydantic import SecretStr

# local imports
from dotty.domain.errors import NodeCookError
from dotty.domain.messages import Json


def _refuse(name: str) -> NoReturn:
    raise ValueError(f"{name} is not allowed in JSON")


def read_json(text: str, source: str) -> Json:
    """Return the value of a JSON text.

    :param text: The JSON.
    :param source: Where it comes from, for the error.
    :raises NodeCookError: If it is not JSON.
    """
    try:
        return json.loads(text, parse_constant=_refuse)
    except ValueError as error:
        raise NodeCookError(f"{source} is not JSON: {error}") from error


def file_key(key: SecretStr | None, *, wanted: bool) -> str | None:
    """Return the key of a file, or None if it is not encrypted.

    :raises NodeCookError: If a key is needed and missing.
    """
    if not wanted:
        return None
    if key is None or not key.get_secret_value():
        raise NodeCookError(
            "Set the key to a variable of the server, such as "
            "${ENV_VAR.DOTTY_FILE_KEY}. Make one with: openssl rand -base64 32"
        )
    return key.get_secret_value()
