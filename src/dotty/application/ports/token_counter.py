"""Token estimates."""

from __future__ import annotations

# system imports
from typing import Protocol

# local imports
from dotty.domain.messages import Message


class TokenCounter(Protocol):
    """Estimates tokens without calling a model."""

    def count_text(self, text: str) -> int:
        """Estimate the tokens of a text."""
        ...

    def count_message(self, message: Message) -> int:
        """Estimate the tokens of a message."""
        ...
