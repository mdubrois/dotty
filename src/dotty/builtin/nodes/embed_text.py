"""The ``embed-text`` node type."""

from __future__ import annotations

# third-party imports
from pydantic import BaseModel, Field, SecretStr

# local imports
from dotty.builtin.requests import DEFAULT_EMBEDDING_MODEL, PrivacyInputs
from dotty.domain.node import CookContext, Node, NodeDefinition, register_node
from dotty.domain.port_types import Vector
from dotty.domain.services import EmbeddingRequest
from dotty.domain.usage import TokenUsage, zero_usage


class EmbedTextInputs(PrivacyInputs):
    """Inputs of the embed-text node."""

    texts: list[str]
    model: str = Field(default=DEFAULT_EMBEDDING_MODEL, min_length=1)
    provider: str = "openrouter"
    api_key: SecretStr = Field(
        default=SecretStr("${ENV_VAR.OPENROUTER_API_KEY}"), title="API key"
    )


class EmbedTextOutputs(BaseModel):
    """Outputs of the embed-text node."""

    embeddings: list[Vector]
    usage: TokenUsage


@register_node
class EmbedText(Node[EmbedTextInputs, EmbedTextOutputs]):
    """Turn texts into vectors."""

    definition = NodeDefinition(
        name="embed-text",
        description="Compute the embedding of each text.",
        version="0.1.0",
        consumes_tokens=True,
    )

    async def cook(
        self, inputs: EmbedTextInputs, context: CookContext
    ) -> EmbedTextOutputs:
        """Embed the texts."""
        if not inputs.texts:
            return EmbedTextOutputs(embeddings=[], usage=zero_usage(inputs.model))
        reply = await context.services.embeddings.embed(
            EmbeddingRequest(
                provider=inputs.provider,
                model=inputs.model,
                api_key=inputs.api_key.get_secret_value(),
                texts=tuple(inputs.texts),
                data_collection=inputs.data_collection,
                zdr=inputs.zdr,
            )
        )
        return EmbedTextOutputs(embeddings=reply.vectors, usage=reply.usage)
