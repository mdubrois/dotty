"""Chat completions."""

from __future__ import annotations

# system imports
from collections.abc import Callable
from typing import Protocol

# local imports
from dotty.domain.services import InferenceReply, InferenceRequest, ModelRef


class InferenceProvider(Protocol):
    """A provider of language models."""

    async def complete(
        self, request: InferenceRequest, on_text: Callable[[str], None]
    ) -> InferenceReply:
        """Ask for a completion.

        :param request: What to send.
        :param on_text: Called with each part of the text.
        :raises ProviderError: With the usage of what was consumed.
        """
        ...

    async def context_window(self, request: ModelRef) -> int | None:
        """Return the context window of a model, or None if unknown."""
        ...
