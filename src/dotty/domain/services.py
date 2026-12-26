"""What node code can ask of the outside world.

The same calls work inside the engine and from a worker process, so every
method takes exactly one argument, and both ends can be written as JSON.
"""

from __future__ import annotations

# system imports
from typing import Any, Literal, Protocol, Self, TypeAlias

# third-party imports
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

# local imports
from dotty.domain.messages import Message, ServerSpec, ToolCall, ToolResult, ToolSpec
from dotty.domain.usage import TokenUsage


class _Request(BaseModel):
    """Base of the requests and replies of this module."""

    model_config = ConfigDict(frozen=True, extra="forbid")


DataCollection: TypeAlias = Literal["allow", "deny"]


class PrivacyRules(BaseModel):
    """What a provider may do with what it is sent."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    data_collection: DataCollection = "allow"
    zdr: bool = False


class _ModelRequest(_Request):
    """A request that sends content to a model."""

    data_collection: DataCollection = "allow"
    zdr: bool = False

    def with_rules(self, rules: PrivacyRules) -> Self:
        """Return the request with the strictest of its rules and others."""
        deny = "deny" in (self.data_collection, rules.data_collection)
        return self.model_copy(
            update={
                "data_collection": "deny" if deny else "allow",
                "zdr": self.zdr or rules.zdr,
            }
        )


class InferenceRequest(_ModelRequest):
    """A chat completion to ask of a provider."""

    provider: str = "openrouter"
    model: str
    api_key: str = Field(repr=False)
    messages: tuple[Message, ...]
    tools: tuple[ToolSpec, ...] = ()
    web_search: bool = False
    temperature: float | None = None
    max_tokens: int | None = None
    response_schema: dict[str, Any] | None = None
    max_retries: int = 2
    stream_port: str | None = None


class InferenceReply(_Request):
    """The answer of a model."""

    text: str
    tool_calls: tuple[ToolCall, ...] = ()
    reasoning_details: list[dict[str, Any]] | None = None
    finish_reason: str | None = None
    usage: TokenUsage


class EmbeddingRequest(_ModelRequest):
    """Texts to embed."""

    provider: str = "openrouter"
    model: str
    api_key: str = Field(repr=False)
    texts: tuple[str, ...]


class EmbeddingReply(_Request):
    """One vector per text, in the same order."""

    vectors: list[list[float]]
    usage: TokenUsage


class ModelRef(_Request):
    """A model of a provider."""

    provider: str = "openrouter"
    model: str


class ToolCallRequest(_Request):
    """A tool to call, with arguments that were parsed already."""

    tool: ToolSpec
    call_id: str
    arguments: dict[str, Any]


class FileRequest(_Request):
    """A text file to read. With a key, it is decrypted."""

    path: str
    key: str | None = Field(default=None, repr=False)


class SaveFileRequest(FileRequest):
    """A text file to write. With a key, it is encrypted."""

    text: str = Field(repr=False)


class WebRequest(_Request):
    """A request to a web server."""

    method: Literal["GET", "POST"]
    url: str
    headers: dict[str, str] = Field(default_factory=dict, repr=False)
    token: str | None = Field(default=None, repr=False)
    body: str | None = Field(default=None, repr=False)
    timeout_seconds: float = Field(default=30.0, gt=0)


class WebReply(_Request):
    """What a web server answered."""

    status: int
    content_type: str
    text: str


class InferenceService(Protocol):
    """Chat completions."""

    async def complete(self, request: InferenceRequest) -> InferenceReply:
        """Ask a model for a completion, streaming it to ``stream_port``."""
        ...

    async def context_window(self, request: ModelRef) -> int | None:
        """Return the context window of a model, or None if unknown."""
        ...


class EmbeddingService(Protocol):
    """Text embeddings."""

    async def embed(self, request: EmbeddingRequest) -> EmbeddingReply:
        """Embed texts."""
        ...


class ToolService(Protocol):
    """Tools of MCP servers, and local ones."""

    async def list_tools(self, request: ServerSpec) -> list[ToolSpec]:
        """List the tools of a server."""
        ...

    async def call_tool(self, request: ToolCallRequest) -> ToolResult:
        """Validate the arguments, then call a tool."""
        ...


class TokenService(Protocol):
    """Token estimates."""

    async def count_texts(self, request: list[str]) -> list[int]:
        """Estimate the tokens of each text."""
        ...

    async def count_messages(self, request: list[Message]) -> list[int]:
        """Estimate the tokens of each message."""
        ...


class FileService(Protocol):
    """Text files of the computer that runs the engine."""

    async def read(self, request: FileRequest) -> str:
        """Return the text of a file."""
        ...

    async def save(self, request: SaveFileRequest) -> str:
        """Write a file, replacing it if it exists, and return its full path."""
        ...


class WebService(Protocol):
    """Requests to web servers."""

    async def send(self, request: WebRequest) -> WebReply:
        """Send a request once. An answer that is an error raises."""
        ...


class Services(Protocol):
    """Everything available as ``context.services``."""

    inference: InferenceService
    embeddings: EmbeddingService
    tools: ToolService
    tokens: TokenService
    files: FileService
    web: WebService


SERVICE_METHODS: dict[tuple[str, str], tuple[TypeAdapter[Any], TypeAdapter[Any]]] = {
    ("inference", "complete"): (
        TypeAdapter(InferenceRequest),
        TypeAdapter(InferenceReply),
    ),
    ("inference", "context_window"): (TypeAdapter(ModelRef), TypeAdapter(int | None)),
    ("embeddings", "embed"): (
        TypeAdapter(EmbeddingRequest),
        TypeAdapter(EmbeddingReply),
    ),
    ("tools", "list_tools"): (TypeAdapter(ServerSpec), TypeAdapter(list[ToolSpec])),
    ("tools", "call_tool"): (TypeAdapter(ToolCallRequest), TypeAdapter(ToolResult)),
    ("tokens", "count_texts"): (TypeAdapter(list[str]), TypeAdapter(list[int])),
    ("tokens", "count_messages"): (TypeAdapter(list[Message]), TypeAdapter(list[int])),
    ("files", "read"): (TypeAdapter(FileRequest), TypeAdapter(str)),
    ("files", "save"): (TypeAdapter(SaveFileRequest), TypeAdapter(str)),
    ("web", "send"): (TypeAdapter(WebRequest), TypeAdapter(WebReply)),
}
"""Argument and result types of every method, by service and method name."""
