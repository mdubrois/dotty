"""Messages, tools and model responses."""

from __future__ import annotations

# system imports
from typing import Annotated, Any, Literal, TypeAlias

# third-party imports
from pydantic import BaseModel, ConfigDict, Field

# local imports
from dotty.domain.usage import TokenUsage

SideEffects: TypeAlias = Literal["read_only", "idempotent", "unsafe"]
Json: TypeAlias = Any
"""Any value that can be written as JSON."""


class _Frozen(BaseModel):
    """Base of the immutable models of this module."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class ToolCall(_Frozen):
    """A tool call asked for by a model, with its arguments as received."""

    id: str
    name: str
    arguments: str = "{}"


class ToolResult(_Frozen):
    """What a tool answered."""

    tool_call_id: str
    name: str
    content: str
    is_error: bool = False


class StdioServer(_Frozen):
    """An MCP server started as a program."""

    transport: Literal["stdio"]
    command: str
    args: tuple[str, ...] = ()
    env_vars: tuple[str, ...] = ()


class HttpServer(_Frozen):
    """An MCP server reached over HTTP."""

    transport: Literal["http"]
    url: str
    token_env_var: str | None = None


ServerSpec: TypeAlias = Annotated[
    StdioServer | HttpServer, Field(discriminator="transport")
]


class ToolSpec(_Frozen):
    """A tool that a model can call, and where to find it.

    ``server`` is set for an MCP tool, ``function`` (``module:function``) for
    a local one. ``annotations`` are unverified claims of the server.
    """

    name: str
    description: str = ""
    parameters: dict[str, Any] = Field(
        default_factory=lambda: {"type": "object", "properties": {}}
    )
    server: ServerSpec | None = None
    function: str | None = None
    side_effects: SideEffects = "unsafe"
    annotations: dict[str, Any] = Field(default_factory=dict)


class Message(_Frozen):
    """One message of a conversation."""

    role: Literal["system", "user", "assistant", "tool"]
    content: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    tool_call_id: str | None = None
    reasoning_details: list[dict[str, Any]] | None = None
    source_path: str | None = None
    category: str | None = None
    tokens: int | None = None
    context_tokens: int | None = None


class InferenceResponse(_Frozen):
    """Every output of an inference node, in one value."""

    text: str
    messages: tuple[Message, ...]
    tool_calls: tuple[ToolCall, ...] = ()
    usage: TokenUsage
    finish_reason: str | None = None
