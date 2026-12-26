"""Tools."""

from __future__ import annotations

# system imports
from typing import Protocol

# local imports
from dotty.domain.messages import ServerSpec, ToolResult, ToolSpec
from dotty.domain.services import ToolCallRequest


class ToolClient(Protocol):
    """Lists and calls tools, keeping one connection per server."""

    async def list_tools(self, server: ServerSpec) -> list[ToolSpec]:
        """List the tools of a server.

        :raises ToolTransportError: If the server cannot be reached.
        """
        ...

    def check_arguments(self, request: ToolCallRequest) -> str | None:
        """Return what is wrong with the arguments, or None."""
        ...

    async def call_tool(self, request: ToolCallRequest) -> ToolResult:
        """Call a tool. Its own failure is a result, not an exception.

        :raises ToolTransportError: If the server cannot be reached.
        """
        ...

    async def close(self) -> None:
        """Close every connection."""
        ...
