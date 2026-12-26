"""What inference and compaction measure and send."""

from __future__ import annotations

# system imports
import json
from collections.abc import Sequence

# third-party imports
from pydantic import BaseModel, Field

# local imports
from dotty.domain.messages import Message, ToolSpec
from dotty.domain.services import DataCollection, Services

DEFAULT_MODEL = "anthropic/claude-haiku-5.5"
"""Model of the nodes that call a language model, unless they name one."""

DEFAULT_EMBEDDING_MODEL = "mongodb/voyage-4-lite"
"""Model of the nodes that embed texts, unless they name one."""


class PrivacyInputs(BaseModel):
    """Inputs of every node that sends content to a model."""

    data_collection: DataCollection = "allow"
    zdr: bool = Field(default=False, title="Zero data retention")


def tool_text(tool: ToolSpec) -> str:
    """Return a tool as the model reads it, to estimate its tokens."""
    return f"{tool.name} {tool.description} {json.dumps(tool.parameters)}"


async def with_tokens(services: Services, messages: Sequence[Message]) -> list[Message]:
    """Return messages that all have an estimate of their tokens."""
    missing = [m for m in messages if m.tokens is None]
    if not missing:
        return list(messages)
    counts = iter(await services.tokens.count_messages(missing))
    return [
        (
            message.model_copy(update={"tokens": next(counts)})
            if message.tokens is None
            else message
        )
        for message in messages
    ]


async def fixed_tokens(
    services: Services,
    *,
    system: str | None,
    prompt: str | None,
    tools: Sequence[ToolSpec],
    history: Sequence[Message],
) -> int:
    """Estimate what a request holds besides its history.

    Tools are already counted in a history whose size was reported.
    """
    texts = [text for text in (system, prompt) if text]
    if all(message.context_tokens is None for message in history):
        texts += [tool_text(tool) for tool in tools]
    return sum(await services.tokens.count_texts(texts)) if texts else 0
