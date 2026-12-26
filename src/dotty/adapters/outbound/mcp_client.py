"""Tools of MCP servers, through FastMCP, and local functions."""

from __future__ import annotations

# system imports
import asyncio
import inspect
import json
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

# third-party imports
import jsonschema
import referencing

# local imports
from dotty.adapters.outbound.bearer import bearer
from dotty.application.hooks import load_function
from dotty.application.ports.environment import Environment
from dotty.domain.errors import NodeCookError, ToolTransportError
from dotty.domain.messages import (
    HttpServer,
    ServerSpec,
    StdioServer,
    ToolResult,
    ToolSpec,
)
from dotty.domain.services import ToolCallRequest

if TYPE_CHECKING:
    # third-party imports
    from fastmcp import Client
    from fastmcp.client.transports import ClientTransport

TransportFactory = Callable[[ServerSpec], "ClientTransport"]
_BASE_ENV = ("PATH", "HOME", "LANG", "TMPDIR")


def make_transport(
    server: StdioServer | HttpServer, environment: Environment
) -> ClientTransport:
    """Return the transport of a server.

    :param server: Its description, which names environment variables.
    :param environment: Gives their values.
    :raises ToolTransportError: If a variable is not set, or cannot be a token.
    """
    # third-party imports
    from fastmcp.client.transports import StdioTransport, StreamableHttpTransport

    def read(name: str) -> str:
        value = environment.get(name)
        if value is None:
            raise ToolTransportError(
                f"Environment variable {name} of the MCP server is not set.",
                acted=False,
            )
        return value

    def authorization(name: str) -> str:
        header = bearer(read(name))
        if header is None:
            raise ToolTransportError(
                f"Environment variable {name} of the MCP server is not a token: it is "
                "empty, or has characters that a header cannot hold.",
                acted=False,
            )
        return header

    if isinstance(server, HttpServer):
        headers = (
            {"Authorization": authorization(server.token_env_var)}
            if server.token_env_var
            else None
        )
        return StreamableHttpTransport(server.url, headers=headers)
    env = {
        name: value
        for name in _BASE_ENV
        if (value := environment.get(name)) is not None
    }
    env |= {name: read(name) for name in server.env_vars}
    return StdioTransport(server.command, list(server.args), env=env)


def _content_text(blocks: list[Any], structured: Any) -> str:  # noqa: ANN401
    """Return the text of a tool result; other content as JSON."""
    parts = []
    for block in blocks:
        text = getattr(block, "text", None)
        parts.append(text if text is not None else block.model_dump_json())
    if not parts and structured is not None:
        return json.dumps(structured, ensure_ascii=False)
    return "\n".join(parts)


class ToolConnections:
    """Calls tools, with one client per server for a whole run."""

    def __init__(
        self, environment: Environment, transport: TransportFactory | None = None
    ) -> None:
        """Create the client. Connections open when they are needed.

        :param environment: Gives the variables that servers name.
        :param transport: Replaces how servers are reached, in tests.
        """
        self._environment = environment
        self._transport = transport or (
            lambda server: make_transport(server, environment)
        )
        self._clients: dict[str, Client] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def _clean(self, server: ServerSpec, error: BaseException) -> str:
        """Return an error without the values given to the server."""
        names = (
            (server.token_env_var,)
            if isinstance(server, HttpServer)
            else server.env_vars
        )
        text = str(error) or type(error).__name__
        for name in names:
            value = self._environment.get(name) if name else None
            for form in (value, value.strip()) if value else ():
                text = text.replace(form, "***") if form else text
        return text

    async def _client(self, server: ServerSpec) -> Client:
        # Imported when needed, because it takes more than a second.
        # third-party imports
        from fastmcp import Client

        key = server.model_dump_json()
        async with self._locks.setdefault(key, asyncio.Lock()):
            if key not in self._clients:
                try:
                    client = Client(self._transport(server))
                    await client.__aenter__()
                except ToolTransportError:
                    raise
                except Exception as error:
                    raise ToolTransportError(
                        "Cannot connect to the MCP server: "
                        f"{self._clean(server, error)}",
                        acted=False,
                    ) from None
                self._clients[key] = client
            return self._clients[key]

    async def list_tools(self, server: ServerSpec) -> list[ToolSpec]:
        """List the tools of a server.

        :raises ToolTransportError: If the server cannot be reached.
        """
        client = await self._client(server)
        try:
            tools = await client.list_tools()
        except Exception as error:
            raise ToolTransportError(
                f"Cannot list the tools: {self._clean(server, error)}"
            ) from None
        result = []
        for tool in tools:
            data = tool.model_dump(mode="json", by_alias=True)
            result.append(
                ToolSpec(
                    name=data["name"],
                    description=data.get("description") or "",
                    parameters=data["inputSchema"],
                    server=server,
                    annotations={
                        key: value
                        for key, value in (data.get("annotations") or {}).items()
                        if value is not None
                    },
                )
            )
        return result

    def check_arguments(self, request: ToolCallRequest) -> str | None:
        """Validate arguments against the JSON Schema of the tool.

        References to other documents are never fetched.
        """
        validator = jsonschema.validators.validator_for(
            request.tool.parameters, jsonschema.Draft202012Validator
        )
        try:
            validator.check_schema(request.tool.parameters)
            errors = validator(
                request.tool.parameters, registry=referencing.Registry()
            ).iter_errors(request.arguments)
            problems = [f"{error.json_path}: {error.message}" for error in errors]
        except jsonschema.SchemaError as error:
            return f"the schema of the tool is invalid: {error.message}"
        except referencing.exceptions.Unresolvable as error:
            return f"the schema of the tool is incomplete: {error}"
        return "; ".join(problems) or None

    async def call_tool(self, request: ToolCallRequest) -> ToolResult:
        """Call a tool. Its own failure is a result, not an exception.

        :raises ToolTransportError: If the server cannot be reached.
        """
        tool = request.tool
        if tool.server is None:
            text, failed = await self._call_function(request)
        else:
            client = await self._client(tool.server)
            try:
                found = await client.call_tool(
                    tool.name, request.arguments, raise_on_error=False
                )
            except Exception as error:
                raise ToolTransportError(
                    f"The connection failed while calling {tool.name}: "
                    f"{self._clean(tool.server, error)}"
                ) from None
            text = _content_text(found.content, found.structured_content)
            failed = found.is_error
        return ToolResult(
            tool_call_id=request.call_id, name=tool.name, content=text, is_error=failed
        )

    @staticmethod
    async def _call_function(request: ToolCallRequest) -> tuple[str, bool]:
        """Call a local function, sync or async, with keyword arguments."""
        if request.tool.function is None:
            raise ToolTransportError(
                f"Tool {request.tool.name!r} has neither server nor function.",
                acted=False,
            )
        try:
            function = load_function(request.tool.function)
        except NodeCookError as error:
            raise ToolTransportError(str(error), acted=False) from error
        try:
            if inspect.iscoroutinefunction(function):
                value = await function(**request.arguments)
            else:
                value = await asyncio.to_thread(function, **request.arguments)
        except Exception as error:
            return f"{type(error).__name__}: {error}", True
        if isinstance(value, str):
            return value, False
        return json.dumps(value, ensure_ascii=False, default=str), False

    async def close(self) -> None:
        """Close every connection."""
        clients, self._clients = list(self._clients.values()), {}
        for client in clients:
            await client.close()
