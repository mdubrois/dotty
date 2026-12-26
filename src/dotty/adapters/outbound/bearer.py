"""The header that carries a key or a token."""

from __future__ import annotations

# system imports
import re

_PRINTABLE = re.compile(r"[ -~]+")


def bearer(secret: str) -> str | None:
    """Return the value of an ``Authorization`` header.

    The libraries quote a header that they refuse, so it must be checked before.
    The line break that ends many files of secrets is not part of the secret.

    :returns: The value, or None if no header can hold the secret.
    """
    value = secret.strip()
    return f"Bearer {value}" if _PRINTABLE.fullmatch(value) else None
