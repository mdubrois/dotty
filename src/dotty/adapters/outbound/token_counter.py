"""Token estimates from the length of texts."""

from __future__ import annotations

# local imports
from dotty.domain.messages import Message

CHARACTERS_PER_TOKEN = 4
MESSAGE_OVERHEAD = 4


class LengthTokenCounter:
    """Counts one token for four characters."""

    def count_text(self, text: str) -> int:
        """Estimate the tokens of a text."""
        return -(-len(text) // CHARACTERS_PER_TOKEN)

    def count_message(self, message: Message) -> int:
        """Estimate the tokens of a message, with its calls and reasoning."""
        size = len(message.content)
        for call in message.tool_calls:
            size += len(call.name) + len(call.arguments)
        for detail in message.reasoning_details or ():
            size += sum(len(v) for v in detail.values() if isinstance(v, str))
        return MESSAGE_OVERHEAD - (-size // CHARACTERS_PER_TOKEN)
