"""Text embeddings."""

from __future__ import annotations

# system imports
from typing import Protocol

# local imports
from dotty.domain.services import EmbeddingReply, EmbeddingRequest


class EmbeddingProvider(Protocol):
    """A provider of embedding models."""

    async def embed(self, request: EmbeddingRequest) -> EmbeddingReply:
        """Embed texts.

        :raises ProviderError: If the provider failed.
        """
        ...
