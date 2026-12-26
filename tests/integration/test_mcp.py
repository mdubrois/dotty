# system imports
import sys

# third-party imports
import pytest
from fastmcp import FastMCP
from fastmcp.client.transports import FastMCPTransport

# local imports
from dotty.adapters.outbound.mcp_client import ToolConnections
from helpers import API, KEY, MODEL, FakeEnvironment, make_engine, make_graph, reply

SERVER = '''
import os
from fastmcp import FastMCP

mcp = FastMCP("stdio")


@mcp.tool
def show(name: str) -> str:
    """Return a variable."""
    return os.environ.get(name, "nothing")


mcp.run(show_banner=False)
'''


def make_server(log):
    server = FastMCP("test")

    @server.tool(annotations={"readOnlyHint": True})
    def add(a: int, b: int) -> int:
        """Add numbers."""
        log.append((a, b))
        return a + b

    @server.tool
    def fail() -> str:
        """Always fail."""
        raise ValueError("tool broke")

    return server


def tools_graph(engine, server, call, **inputs):
    graph = make_graph(engine)
    graph.add_output("result", "tool_result")
    graph.add_output("tools", "list[tool_spec]")
    tools = graph.add(
        "builtin:mcp-list-tools", name="tools", inputs={"server": server, **inputs}
    )
    run = graph.add("builtin:tool-execution", name="run", inputs={"tool_call": call})
    tools.outputs.tools > run.inputs.tools
    tools.outputs.tools > graph.outputs.tools
    run.outputs.result > graph.outputs.result
    return graph


def in_memory(log, opened):
    environment = FakeEnvironment(OPENROUTER_API_KEY=KEY)

    def transport(server):
        opened.append(server)
        return FastMCPTransport(make_server(log))

    return make_engine(
        environment=environment,
        tool_client=lambda: ToolConnections(environment, transport),
    )


HTTP = {"transport": "http", "url": "http://unused.test/mcp"}


async def test_in_memory_server(folder):
    log, opened = [], []
    engine = in_memory(log, opened)
    call = {"id": "1", "name": "add", "arguments": '{"a": 1, "b": 2}'}
    first = await engine.cook(tools_graph(engine, HTTP, call), cook_folder=folder)
    assert first.outputs["result"].content == "3", first.errors
    assert len(opened) == 1, "one client per server and run"
    assert {t.side_effects for t in first.outputs["tools"]} == {"unsafe"}
    await engine.cook(first.cook_path, recook=["run"])
    await engine.cook(first.cook_path)
    assert log == [(1, 2), (1, 2)]


async def test_listed_tools_feed_an_agent_loop(folder, api):
    log = []
    engine = in_memory(log, [])
    api.post(f"{API}/chat/completions").mock(
        side_effect=[reply(calls=[("1", "add", '{"a": 1, "b": 2}')]), reply("three")]
    )
    graph = make_graph(engine)
    graph.add_output("text", str)
    tools = graph.add(
        "builtin:mcp-list-tools",
        name="tools",
        inputs={"server": HTTP, "side_effects": {"add": "read_only"}},
    )
    agent = graph.add(
        "builtin:agent-loop", name="agent", inputs={"model": MODEL, "prompt": "1 + 2?"}
    )
    tools.outputs.tools > agent.inputs.tools
    agent.outputs.text > graph.outputs.text
    result = await engine.cook(graph, cook_folder=folder)
    assert result.outputs == {"text": "three"}, result.errors
    assert log == [(1, 2)]


async def test_tool_failures_are_results(folder):
    engine = in_memory([], [])
    graph = tools_graph(engine, HTTP, {"id": "1", "name": "fail"})
    result = await engine.cook(graph, cook_folder=folder)
    assert result.status == "cooked"
    assert result.outputs["result"].is_error
    assert "tool broke" in result.outputs["result"].content


async def test_side_effects(folder):
    engine = in_memory([], [])
    graph = tools_graph(
        engine,
        HTTP,
        {"id": "1", "name": "fail"},
        trust_annotations=True,
        side_effects={"fail": "idempotent"},
    )
    result = await engine.cook(graph, cook_folder=folder)
    effects = {t.name: t.side_effects for t in result.outputs["tools"]}
    assert effects == {"add": "read_only", "fail": "idempotent"}


async def test_transport_failures_are_uncertain(folder):
    log = []
    engine = in_memory(log, [])
    call = {"id": "1", "name": "add", "arguments": '{"a": 1, "b": 2}'}
    graph = tools_graph(engine, HTTP, call)

    class Broken(ToolConnections):
        async def call_tool(self, request):
            await super().call_tool(request)
            # local imports
            from dotty.domain.errors import ToolTransportError

            raise ToolTransportError("connection lost")

    working = engine.service.adapters.tool_client
    client = working()
    object.__setattr__(
        engine.service.adapters,
        "tool_client",
        lambda: Broken(client._environment, client._transport),
    )
    first = await engine.cook(graph, cook_folder=folder)
    assert "connection lost" in first.errors["run"]
    object.__setattr__(engine.service.adapters, "tool_client", working)
    second = await engine.cook(first.cook_path)
    assert "may have happened" in second.errors["run"] and log == [(1, 2)]
    third = await engine.cook(first.cook_path, recook=["run"])
    assert third.status == "cooked" and len(log) == 2


async def test_stdio_server(folder, tmp_path):
    script = tmp_path / "server.py"
    script.write_text(SERVER)
    engine = make_engine(environment=FakeEnvironment(MCP_TOKEN=KEY, OTHER="hidden"))
    server = {
        "transport": "stdio",
        "command": sys.executable,
        "args": [str(script)],
        "env_vars": ["MCP_TOKEN"],
    }
    call = {"id": "1", "name": "show", "arguments": '{"name": "OTHER"}'}
    graph = tools_graph(engine, server, call)
    result = await engine.cook(graph, cook_folder=folder)
    assert result.status == "cooked", result.errors
    assert result.outputs["result"].content == "nothing"
    server["env_vars"] = ["MISSING"]
    result = await engine.cook(tools_graph(engine, server, call), cook_folder=folder)
    assert "MISSING" in result.errors["tools"]


async def test_a_server_that_is_down_does_nothing(folder):
    log, down = [], []
    environment = FakeEnvironment()

    def transport(server):
        if down:
            raise ConnectionError("refused")
        return FastMCPTransport(make_server(log))

    engine = make_engine(
        environment=environment,
        tool_client=lambda: ToolConnections(environment, transport),
    )
    call = {"id": "1", "name": "add", "arguments": '{"a": 1, "b": 2}'}
    listed = await engine.cook(tools_graph(engine, HTTP, call), cook_folder=folder)
    tools = [tool.model_dump(mode="json") for tool in listed.outputs["tools"]]
    graph = make_graph(engine)
    graph.add(
        "builtin:tool-execution", name="run", inputs={"tools": tools, "tool_call": call}
    )
    log.clear()
    down.append(True)
    failed = await engine.cook(graph, cook_folder=folder)
    assert "Cannot connect" in failed.errors["run"]
    down.clear()
    again = await engine.cook(failed.cook_path)
    assert again.status == "cooked", again.errors
    assert log == [(1, 2)]


def test_the_token_of_a_server_is_never_quoted():
    # local imports
    from dotty.adapters.outbound.mcp_client import make_transport
    from dotty.domain.errors import ToolTransportError
    from dotty.domain.messages import HttpServer

    server = HttpServer(**HTTP, token_env_var="MCP_TOKEN")  # noqa: S106
    environment = FakeEnvironment(MCP_TOKEN="tok3n\n")  # noqa: S106
    headers = make_transport(server, environment).headers
    assert headers == {"Authorization": "Bearer tok3n"}
    environment.values["MCP_TOKEN"] = "tok3n\nmore"  # noqa: S105
    with pytest.raises(ToolTransportError) as caught:
        make_transport(server, environment)
    assert "tok3n" not in str(caught.value)
