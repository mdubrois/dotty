"""What one leaf node says and asks for while it cooks."""

from __future__ import annotations

# system imports
import asyncio
import threading
from collections.abc import Iterable, Mapping
from typing import Any

# local imports
from dotty.application.event_log import EventLog, utc_text
from dotty.application.ports.adapters import Adapters
from dotty.application.ports.embedding_provider import EmbeddingProvider
from dotty.application.ports.file_access import FileAccess
from dotty.application.ports.inference_provider import InferenceProvider
from dotty.application.ports.token_counter import TokenCounter
from dotty.application.ports.tool_client import ToolClient
from dotty.application.ports.web_client import WebClient
from dotty.domain.errors import (
    NodeCookError,
    ProviderError,
    ToolTransportError,
    WebError,
)
from dotty.domain.events import NodeChunk, NodeLog
from dotty.domain.messages import Json, Message, ServerSpec, ToolResult, ToolSpec
from dotty.domain.services import (
    EmbeddingReply,
    EmbeddingRequest,
    FileRequest,
    InferenceReply,
    InferenceRequest,
    ModelRef,
    PrivacyRules,
    SaveFileRequest,
    ToolCallRequest,
    WebReply,
    WebRequest,
)
from dotty.domain.usage import TokenUsage

CHUNK_SECONDS = 0.05
_FLUSH = object()
_END = object()


def redact(value: Json, secrets: Iterable[str]) -> Json:
    """Return a value in which every secret is replaced by ``***``.

    Secrets are sent without the spaces and line breaks around them, so others can
    quote them that way.
    """
    forms = {form for secret in secrets for form in (secret, secret.strip()) if form}
    # The longest first: one can contain another.
    return _hide(value, sorted(forms, key=len, reverse=True)) if forms else value


def _hide(value: Json, secrets: list[str]) -> Json:
    if isinstance(value, str):
        for secret in secrets:
            value = value.replace(secret, "***")
        return value
    if isinstance(value, dict):
        return {
            _hide(key, secrets): _hide(item, secrets) for key, item in value.items()
        }
    if isinstance(value, list | tuple):
        return [_hide(item, secrets) for item in value]
    return value


class CookSession:
    """Collects logs, streamed text and usage. Also is the services."""

    def __init__(
        self,
        *,
        uid: str,
        path: str,
        events: EventLog,
        adapters: Adapters,
        secrets: set[str],
        tools: ToolClient,
        privacy: PrivacyRules,
        encrypted: bool,
    ) -> None:
        """Create the session of one cook.

        ``privacy`` applies to every request to a model, whatever the node asks.
        If the cook is ``encrypted``, so is every file that it saves.
        """
        self.privacy = privacy
        self.secrets = secrets
        self.usages: list[TokenUsage] = []
        self.logs: list[dict[str, Any]] = []
        self.action_began = False
        self._uid, self._path = uid, path
        self._events, self._clock = events, adapters.clock
        self._queue: asyncio.Queue[Any] = asyncio.Queue()
        self._loop = asyncio.get_running_loop()
        self._thread = threading.get_ident()
        self.inference = _Inference(self, adapters.inference, adapters.tokens)
        self.embeddings = _Embeddings(self, adapters.embeddings)
        self.tools = _Tools(self, tools)
        self.tokens = _Tokens(adapters.tokens)
        self.files = _Files(self, adapters.files, encrypted=encrypted)
        self.web = _Web(self, adapters.web)

    def log(self, level: str, message: str) -> None:
        """Record a log message, from any thread."""
        self._put(("log", level, str(message)))

    def chunk(self, port: str, text: str) -> None:
        """Record a part of a text output, from any thread."""
        self._put(("chunk", port, text))

    def _put(self, item: Json) -> None:
        if threading.get_ident() == self._thread:
            self._queue.put_nowait(item)
        else:
            self._loop.call_soon_threadsafe(self._queue.put_nowait, item)

    def end(self) -> None:
        """Let ``pump`` finish once everything was sent."""
        # Messages of other threads may still wait in the loop: go after them.
        self._loop.call_soon(self._queue.put_nowait, _END)

    async def pump(self) -> None:
        """Turn what the node says into events, grouping its text."""
        pending: dict[str, str] = {}
        timer: asyncio.Task[None] | None = None

        async def flush_later() -> None:
            await self._clock.sleep(CHUNK_SECONDS)
            self._queue.put_nowait(_FLUSH)

        def flush() -> None:
            for port, text in pending.items():
                self._events.emit(
                    NodeChunk,
                    self._uid,
                    self._path,
                    port=port,
                    value=redact(text, self.secrets),
                )
            pending.clear()

        async with asyncio.TaskGroup() as group:
            while (item := await self._queue.get()) is not _END:
                if item is _FLUSH:
                    flush()
                    timer = None
                elif item[0] == "log":
                    self._log(item[1], redact(item[2], self.secrets))
                elif item[2]:
                    pending[item[1]] = pending.get(item[1], "") + item[2]
                    timer = timer or group.create_task(flush_later())
            if timer is not None:
                timer.cancel()
            flush()

    def _log(self, level: str, message: str) -> None:
        self.logs.append(
            {"time": utc_text(self._clock), "level": level, "message": message}
        )
        self._events.emit(NodeLog, self._uid, self._path, level=level, message=message)


class _Inference:
    """Chat completions, counted and streamed for one cook."""

    def __init__(
        self,
        session: CookSession,
        providers: Mapping[str, InferenceProvider],
        tokens: TokenCounter,
    ) -> None:
        self._session = session
        self._providers = providers
        self._tokens = tokens

    def _provider(self, name: str) -> InferenceProvider:
        if name not in self._providers:
            known = ", ".join(self._providers)
            raise ProviderError(f"Unknown provider {name!r}. Use one of {known}.")
        return self._providers[name]

    async def complete(self, request: InferenceRequest) -> InferenceReply:
        """Ask a model, stream its text and count what it consumed."""
        session = self._session
        session.secrets.add(request.api_key)
        request = request.with_rules(session.privacy)
        port = request.stream_port

        def on_text(text: str) -> None:
            if port:
                session.chunk(port, text)

        try:
            reply = await self._provider(request.provider).complete(request, on_text)
        except ProviderError as error:
            if error.usage is not None:
                session.usages.append(error.usage)
            raise
        session.usages.append(reply.usage)
        return reply

    async def context_window(self, request: ModelRef) -> int | None:
        """Return the context window of a model, or None if unknown."""
        return await self._provider(request.provider).context_window(request)


class _Embeddings:
    """Embeddings, counted for one cook."""

    def __init__(
        self, session: CookSession, providers: Mapping[str, EmbeddingProvider]
    ) -> None:
        self._session = session
        self._providers = providers

    async def embed(self, request: EmbeddingRequest) -> EmbeddingReply:
        """Embed texts and count what it consumed."""
        self._session.secrets.add(request.api_key)
        request = request.with_rules(self._session.privacy)
        if request.provider not in self._providers:
            known = ", ".join(self._providers)
            raise ProviderError(
                f"Unknown provider {request.provider!r}. Use one of {known}."
            )
        reply = await self._providers[request.provider].embed(request)
        self._session.usages.append(reply.usage)
        return reply


class _Tools:
    """Tools, noting when an action begins."""

    def __init__(self, session: CookSession, client: ToolClient) -> None:
        self._session = session
        self._client = client

    async def list_tools(self, request: ServerSpec) -> list[ToolSpec]:
        """List the tools of a server."""
        return await self._client.list_tools(request)

    async def call_tool(self, request: ToolCallRequest) -> ToolResult:
        """Validate the arguments, then call a tool."""
        problem = await asyncio.to_thread(self._client.check_arguments, request)
        if problem is not None:
            return ToolResult(
                tool_call_id=request.call_id,
                name=request.tool.name,
                content=f"Invalid arguments: {problem}",
                is_error=True,
            )
        session = self._session
        before, session.action_began = session.action_began, True
        try:
            return await self._client.call_tool(request)
        except ToolTransportError as error:
            if not error.acted:
                session.action_began = before
            raise


class _Files:
    """Files, whose keys are secrets."""

    def __init__(
        self, session: CookSession, access: FileAccess, *, encrypted: bool
    ) -> None:
        self._session = session
        self._access = access
        self._encrypted = encrypted

    async def read(self, request: FileRequest) -> str:
        """Return the text of a file."""
        if request.key:
            self._session.secrets.add(request.key)
        return await self._access.read(request)

    async def save(self, request: SaveFileRequest) -> str:
        """Write a file, and return its full path."""
        if request.key:
            self._session.secrets.add(request.key)
        elif self._encrypted:
            raise NodeCookError(
                "This cook is encrypted, so it writes nothing readable. "
                "Turn on encrypt to save this file."
            )
        return await self._access.save(request)


class _Web:
    """Web requests, noting when an action begins."""

    def __init__(self, session: CookSession, client: WebClient) -> None:
        self._session = session
        self._client = client

    async def send(self, request: WebRequest) -> WebReply:
        """Send a request once."""
        session = self._session
        if request.token:
            session.secrets.add(request.token)
        if request.method == "GET":
            return await self._client.send(request)
        before, session.action_began = session.action_began, True
        try:
            return await self._client.send(request)
        except WebError as error:
            if not error.acted:
                session.action_began = before
            raise


class _Tokens:
    """Token estimates."""

    def __init__(self, counter: TokenCounter) -> None:
        self._counter = counter

    async def count_texts(self, request: list[str]) -> list[int]:
        """Estimate the tokens of each text."""
        return [self._counter.count_text(text) for text in request]

    async def count_messages(self, request: list[Message]) -> list[int]:
        """Estimate the tokens of each message."""
        return [self._counter.count_message(message) for message in request]
