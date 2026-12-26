"""Chat completions and embeddings from OpenRouter."""

from __future__ import annotations

# system imports
import asyncio
import json
import ssl
from collections.abc import AsyncIterator, Callable
from email.utils import parsedate_to_datetime
from typing import Any

# third-party imports
import httpx

# local imports
from dotty.adapters.outbound.bearer import bearer
from dotty.application.ports.clock import Clock
from dotty.application.ports.token_counter import TokenCounter
from dotty.domain.errors import ProviderError
from dotty.domain.messages import Message, ToolCall, ToolSpec
from dotty.domain.services import (
    EmbeddingReply,
    EmbeddingRequest,
    InferenceReply,
    InferenceRequest,
    ModelRef,
)
from dotty.domain.usage import TokenUsage, sum_usage

BASE_URL = "https://openrouter.ai/api/v1"
FIRST_DELAY = 1.0
LONGEST_DELAY = 60.0
EMBEDDING_ATTEMPTS = 3
WEB_SEARCH = {"type": "openrouter:web_search"}
"""A tool that OpenRouter runs itself, when the model decides to search."""
_TIMEOUT = httpx.Timeout(30.0, read=300.0)


class _RetryableError(Exception):
    """A failure after which the same request may succeed."""

    def __init__(self, message: str, delay: float | None = None) -> None:
        super().__init__(message)
        self.delay = delay


def _retryable(error: Exception) -> _RetryableError:
    if isinstance(error, _RetryableError):
        return error
    if isinstance(error, httpx.LocalProtocolError):
        # Its text quotes what it refuses, which can be a header with the key.
        return _RetryableError(type(error).__name__)
    return _RetryableError(str(error) or type(error).__name__)


def message_to_wire(message: Message) -> dict[str, Any]:
    """Return a message as the API expects it."""
    data: dict[str, Any] = {"role": message.role, "content": message.content}
    if message.tool_calls:
        data["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {"name": call.name, "arguments": call.arguments},
            }
            for call in message.tool_calls
        ]
        data["content"] = message.content or None
    if message.tool_call_id is not None:
        data["tool_call_id"] = message.tool_call_id
    if message.reasoning_details is not None:
        data["reasoning_details"] = message.reasoning_details
    return data


def tool_to_wire(tool: ToolSpec) -> dict[str, Any]:
    """Return a tool as the API expects it."""
    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": tool.description,
            "parameters": tool.parameters,
        },
    }


def routing(request: InferenceRequest | EmbeddingRequest) -> dict[str, Any]:
    """Return the part of a body that chooses who may serve the model.

    It is empty by default, so that the settings of the account apply.
    """
    rules: dict[str, Any] = {}
    if request.data_collection == "deny":
        rules["data_collection"] = "deny"
    if request.zdr:
        rules["zdr"] = True
    return {"provider": rules} if rules else {}


def request_body(request: InferenceRequest) -> dict[str, Any]:
    """Return the body of a chat completion."""
    body: dict[str, Any] = {
        "model": request.model,
        "messages": [message_to_wire(m) for m in request.messages],
        "stream": True,
        **routing(request),
    }
    tools = [tool_to_wire(tool) for tool in request.tools]
    if request.web_search:
        tools.append(WEB_SEARCH)
    if tools:
        body["tools"] = tools
    if request.temperature is not None:
        body["temperature"] = request.temperature
    if request.max_tokens is not None:
        body["max_tokens"] = request.max_tokens
    if request.response_schema is not None:
        body["response_format"] = {
            "type": "json_schema",
            "json_schema": {
                "name": "response",
                "strict": True,
                "schema": request.response_schema,
            },
        }
    return body


def parse_usage(data: dict[str, Any] | None, model: str) -> TokenUsage | None:
    """Read the usage reported by the API, or None if it is incomplete."""
    if not data or data.get("prompt_tokens") is None:
        return None
    prompt = data.get("prompt_tokens_details") or {}
    completion = data.get("completion_tokens_details") or {}
    return TokenUsage(
        input_tokens=data["prompt_tokens"],
        output_tokens=data.get("completion_tokens") or 0,
        cached_input_tokens=prompt.get("cached_tokens") or 0,
        reasoning_tokens=completion.get("reasoning_tokens") or 0,
        cost=data.get("cost"),
        model=model,
    )


class _Reply:
    """Puts the parts of a streamed reply together."""

    def __init__(self) -> None:
        self.text = ""
        self.reasoning: list[dict[str, Any]] = []
        self.calls: dict[int, dict[str, str]] = {}
        self.finish_reason: str | None = None
        self.usage: dict[str, Any] | None = None
        self.started = False

    def add(self, chunk: dict[str, Any], on_text: Callable[[str], None]) -> None:
        if chunk.get("usage"):
            self.usage = chunk["usage"]
        for choice in (chunk.get("choices") or [])[:1]:
            delta = choice.get("delta") or {}
            self.finish_reason = choice.get("finish_reason") or self.finish_reason
            if delta.get("content"):
                self.started = True
                self.text += delta["content"]
                on_text(delta["content"])
            if delta.get("reasoning_details"):
                self.started = True
                self.reasoning += delta["reasoning_details"]
            for part in delta.get("tool_calls") or []:
                self.started = True
                call = self.calls.setdefault(
                    part.get("index", 0), {"id": "", "name": "", "arguments": ""}
                )
                function = part.get("function") or {}
                call["id"] = part.get("id") or call["id"]
                call["name"] = function.get("name") or call["name"]
                call["arguments"] += function.get("arguments") or ""

    def tool_calls(self) -> tuple[ToolCall, ...]:
        return tuple(
            ToolCall(
                id=call["id"] or f"call_{index}",
                name=call["name"],
                arguments=call["arguments"] or "{}",
            )
            for index, call in sorted(self.calls.items())
        )


async def _events(response: httpx.Response) -> AsyncIterator[dict[str, Any]]:
    """Yield the JSON objects of a stream of server-sent events."""
    async for line in response.aiter_lines():
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            return
        yield json.loads(data)


def _error_text(status: int, body: str) -> str:
    try:
        error = json.loads(body)["error"]
        detail = str(error.get("message", error))
    except (ValueError, KeyError, TypeError, AttributeError):
        detail = body[:500]
    advice = {
        401: " Check OPENROUTER_API_KEY.",
        402: " Add credits to the OpenRouter account.",
        404: " Check the model id. With data_collection or zdr, the model also needs "
        "a provider that accepts them.",
    }
    return (
        f"OpenRouter answered {status}: {detail.rstrip('.')}.{advice.get(status, '')}"
    )


class OpenRouter:
    """Calls the OpenRouter API."""

    def __init__(self, clock: Clock, tokens: TokenCounter) -> None:
        """Create the adapter.

        :param clock: Used to wait between attempts.
        :param tokens: Estimates usage that is not reported.
        """
        self._clock = clock
        self._tokens = tokens
        self._windows: dict[str, int] | None = None
        self._windows_lock = asyncio.Lock()
        self._tls: ssl.SSLContext | None = None

    def _client(self, api_key: str | None = None) -> httpx.AsyncClient:
        # Reading the certificates is slow, so it is done once.
        self._tls = self._tls or httpx.create_ssl_context()
        headers = {}
        if api_key:
            authorization = bearer(api_key)
            if authorization is None:
                raise ProviderError(
                    "The API key has characters that a header cannot hold. Check "
                    "the variable that api_key names, OPENROUTER_API_KEY by default."
                )
            headers["Authorization"] = authorization
        return httpx.AsyncClient(
            base_url=BASE_URL, headers=headers, timeout=_TIMEOUT, verify=self._tls
        )

    def _delay(self, attempt: int, response: httpx.Response) -> float | None:
        """Return the delay asked by ``Retry-After``, or None."""
        value = response.headers.get("retry-after")
        if value is None:
            return None
        try:
            return max(0.0, float(value))
        except ValueError:
            pass
        try:
            when = parsedate_to_datetime(value)
            return max(0.0, (when - self._clock.now()).total_seconds())
        except (ValueError, TypeError):
            return None

    async def _check(self, response: httpx.Response, attempt: int) -> None:
        if response.status_code < 400:
            return
        body = (await response.aread()).decode("utf-8", "replace")
        text = _error_text(response.status_code, body)
        if response.status_code == 429 or response.status_code >= 500:
            raise _RetryableError(text, self._delay(attempt, response))
        raise ProviderError(text)

    async def _wait(self, error: _RetryableError, attempt: int) -> None:
        delay = error.delay
        if delay is None:
            delay = min(FIRST_DELAY * 2**attempt, LONGEST_DELAY)
        await self._clock.sleep(delay)

    async def complete(
        self, request: InferenceRequest, on_text: Callable[[str], None]
    ) -> InferenceReply:
        """Ask for a completion, trying again while nothing was streamed.

        :param request: What to send.
        :param on_text: Called with each part of the text.
        :raises ProviderError: With the usage of what was consumed.
        """
        lost: list[TokenUsage] = []
        for attempt in range(request.max_retries + 1):
            reply = _Reply()
            try:
                await self._stream(request, attempt, reply, on_text)
            except (_RetryableError, httpx.TransportError, ValueError) as error:
                retry = _retryable(error)
                if reply.started or reply.usage:
                    lost.append(self._usage(request, reply, complete=False))
                if reply.started or attempt == request.max_retries:
                    raise ProviderError(
                        f"The request to OpenRouter failed: {retry}",
                        sum_usage(lost) if lost else None,
                    ) from error
                await self._wait(retry, attempt)
                continue
            except ProviderError as error:
                if lost and error.usage is None:
                    error.usage = sum_usage(lost)
                raise
            usage = self._usage(request, reply, complete=True)
            return InferenceReply(
                text=reply.text,
                tool_calls=reply.tool_calls(),
                reasoning_details=reply.reasoning or None,
                finish_reason=reply.finish_reason,
                usage=sum_usage([*lost, usage]) if lost else usage,
            )
        raise ProviderError("max_retries must be 0 or more.")

    async def _stream(
        self,
        request: InferenceRequest,
        attempt: int,
        reply: _Reply,
        on_text: Callable[[str], None],
    ) -> None:
        async with (
            self._client(request.api_key) as client,
            client.stream(
                "POST", "/chat/completions", json=request_body(request)
            ) as response,
        ):
            await self._check(response, attempt)
            async for chunk in _events(response):
                reply.add(chunk, on_text)
                error = chunk.get("error")
                if error:
                    text = f"OpenRouter stopped: {error.get('message', error)}"
                    code = error.get("code")
                    if code == 429 or (isinstance(code, int) and code >= 500):
                        raise _RetryableError(text)
                    raise ProviderError(
                        text, self._usage(request, reply, complete=False)
                    )
            if reply.finish_reason is None and not reply.started:
                raise _RetryableError("the stream ended without an answer")
            if reply.finish_reason is None:
                raise _RetryableError("the stream was interrupted")

    def _usage(
        self, request: InferenceRequest, reply: _Reply, *, complete: bool
    ) -> TokenUsage:
        reported = parse_usage(reply.usage, request.model)
        if reported is not None:
            return reported
        output = self._tokens.count_text(reply.text) + sum(
            self._tokens.count_text(call["name"] + call["arguments"])
            for call in reply.calls.values()
        )
        return TokenUsage(
            input_tokens=sum(self._tokens.count_message(m) for m in request.messages)
            + sum(
                self._tokens.count_text(json.dumps(tool_to_wire(tool)))
                for tool in request.tools
            ),
            output_tokens=output,
            model=request.model,
            estimated=True,
        )

    async def context_window(self, request: ModelRef) -> int | None:
        """Return the context window of a model, or None if unknown.

        The list of models is read once per process.

        :raises ProviderError: If the list cannot be read.
        """
        async with self._windows_lock:
            if self._windows is None:
                self._windows = await self._read_windows()
        name = request.model
        # Variants such as "model:nitro" have the window of the model.
        return self._windows.get(name) or self._windows.get(name.split(":")[0])

    async def _read_windows(self) -> dict[str, int]:
        try:
            async with self._client() as client:
                response = await client.get("/models")
                await self._check(response, 0)
                models = response.json()["data"]
        except (_RetryableError, httpx.HTTPError, ValueError, KeyError) as error:
            raise ProviderError(
                f"Cannot read the models of OpenRouter: {error}"
            ) from error
        windows = {}
        for model in models:
            top = model.get("top_provider") or {}
            sizes = [
                size
                for size in (model.get("context_length"), top.get("context_length"))
                if size
            ]
            if sizes:
                windows[model["id"]] = min(sizes)
        return windows

    async def embed(self, request: EmbeddingRequest) -> EmbeddingReply:
        """Embed texts.

        :raises ProviderError: If the API failed three times.
        """
        data = await self._post_embeddings(request)
        items = sorted(data.get("data") or [], key=lambda i: i["index"])
        if len(items) != len(request.texts):
            raise ProviderError(
                f"OpenRouter sent {len(items)} embeddings for "
                f"{len(request.texts)} texts."
            )
        reported = data.get("usage") or {}
        usage = TokenUsage(
            input_tokens=reported.get("prompt_tokens")
            or sum(self._tokens.count_text(text) for text in request.texts),
            output_tokens=0,
            cost=reported.get("cost"),
            model=request.model,
            estimated=not reported.get("prompt_tokens"),
        )
        return EmbeddingReply(
            vectors=[item["embedding"] for item in items], usage=usage
        )

    async def _post_embeddings(self, request: EmbeddingRequest) -> dict[str, Any]:
        body = {
            "model": request.model,
            "input": list(request.texts),
            **routing(request),
        }
        for attempt in range(EMBEDDING_ATTEMPTS):
            try:
                async with self._client(request.api_key) as client:
                    response = await client.post("/embeddings", json=body)
                    await self._check(response, attempt)
                    return response.json()
            except (_RetryableError, httpx.TransportError) as error:
                retry = _retryable(error)
                if attempt == EMBEDDING_ATTEMPTS - 1:
                    raise ProviderError(
                        f"The request to OpenRouter failed: {retry}"
                    ) from error
                await self._wait(retry, attempt)
            except ValueError as error:
                raise ProviderError(
                    f"OpenRouter sent an invalid answer: {error}"
                ) from error
        raise ProviderError("EMBEDDING_ATTEMPTS must be 1 or more.")
