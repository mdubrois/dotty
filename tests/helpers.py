"""Fakes, test nodes and shortcuts shared by the tests."""

# system imports
import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any

# third-party imports
import httpx
from pydantic import BaseModel, SecretStr

# local imports
from dotty import (
    Engine,
    GeneratorResult,
    Graph,
    GraphPatch,
    Message,
    Node,
    NodeDefinition,
    NodeSpec,
    register_node,
)
from dotty.bootstrap import make_registry, make_run_service
from dotty.domain.services import EmbeddingRequest, InferenceRequest

KEY = "sk-very-secret-value"
API = "https://openrouter.ai/api/v1"
MODEL = "test/model"


class FakeClock:
    def __init__(self):
        self.time = datetime(2026, 1, 31, 14, 5, 9, tzinfo=UTC)
        self.sleeps = []

    def now(self):
        return self.time

    def monotonic(self):
        return self.time.timestamp()

    async def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.time += timedelta(seconds=seconds)
        await asyncio.sleep(0)


class FakeEnvironment:
    def __init__(self, **values):
        # system imports
        import os

        self.values = {"PATH": os.environ["PATH"], **values}

    def get(self, name):
        return self.values.get(name)


class TextPorts(BaseModel):
    text: str


class ForceInputs(BaseModel):
    text: str
    secret: SecretStr = SecretStr("${ENV_VAR.OPENROUTER_API_KEY}")


class RepeatInputs(BaseModel):
    times: int
    text: str = "none"


CALLS: list[str] = []
"""Paths of the test nodes that cooked, in order."""
CONTROL: dict[str, Any] = {}
"""What a test wants the test nodes to do."""


def definition(name, **more):
    more.setdefault("version", "0.1.0")
    return NodeDefinition(name=name, description=f"Test {name}.", **more)


@register_node
class Echo(Node[TextPorts, TextPorts]):
    """Return its text, unless the test says otherwise."""

    definition = definition("echo")

    async def cook(self, inputs, context):
        CALLS.append(context.node_path)
        action = CONTROL.get(context.node_path)
        if action is not None:
            value = action(inputs, context)
            if asyncio.iscoroutine(value):
                value = await value
            if value is not None:
                return TextPorts(text=value)
        return TextPorts(text=inputs.text)


@register_node
class SyncEcho(Node[TextPorts, TextPorts]):
    """Return its text from a synchronous method."""

    definition = definition("sync-echo")

    def cook(self, inputs, context):
        CALLS.append(context.node_path)
        context.log("from a thread")
        return TextPorts(text=inputs.text)


@register_node
class Repeat(Node[RepeatInputs, TextPorts]):
    """Repeat a text, which is optional."""

    definition = definition("repeat")

    async def cook(self, inputs, context):
        return TextPorts(text=inputs.text * inputs.times)


@register_node
class Unsafe(Echo, Node[TextPorts, TextPorts]):
    """An echo that must not be repeated."""

    definition = definition("unsafe", side_effects="unsafe")


@register_node
class Leaky(Node[ForceInputs, TextPorts]):
    """Say its secret everywhere it can."""

    definition = definition("leaky")

    async def cook(self, inputs, context):
        value = inputs.secret.get_secret_value()
        context.log(f"the key is {value}")
        context.stream("text", f"key {value}")
        if inputs.text == "fail":
            raise ValueError(f"bad key {value}")
        return TextPorts(text=f"{inputs.text} {value}")


@register_node
class Grow(Node[TextPorts, TextPorts]):
    """Add one echo after itself, that says what it was told."""

    generator = True
    definition = definition("grow")

    async def cook(self, inputs, context):
        CALLS.append(context.node_path)
        name = context.node_path.rpartition("/")[2]
        patch = CONTROL.get("patch") or {
            "nodes": [
                {
                    "name": f"{name}_more",
                    "type": "test:echo",
                    "inputs": {"text": f"{inputs.text} grown"},
                }
            ],
            "forwards": {"text": f"{name}_more.outputs.text"},
        }
        return GeneratorResult(
            TextPorts(text="not forwarded"), GraphPatch.model_validate(patch)
        )


@register_node
class Careless(Node[TextPorts, TextPorts]):
    """Call models without any privacy option."""

    definition = definition("careless")

    async def cook(self, inputs, context):
        request = {"model": MODEL, "api_key": KEY}
        await context.services.embeddings.embed(
            EmbeddingRequest(texts=(inputs.text,), **request)
        )
        message = Message(role="user", content=inputs.text)
        answer = await context.services.inference.complete(
            InferenceRequest(messages=(message,), **request)
        )
        return TextPorts(text=answer.text)


TEST_NODES = [Echo, SyncEcho, Repeat, Unsafe, Leaky, Grow, Careless]


def make_engine(libraries=(), environment=None, tool_client=None, **more):
    env = environment or FakeEnvironment(OPENROUTER_API_KEY=KEY)
    service = make_run_service(
        make_registry(libraries, {"test": TEST_NODES}),
        clock=more.pop("clock", None) or FakeClock(),
        environment=env,
        tool_client=tool_client,
        **more,
    )
    return Engine(service=service)


def make_graph(engine, name="g", **more):
    return Graph(name, "Test.", "0.1.0", registry=engine.registry, **more)


def chain(engine, *names, type="test:echo", text="hello"):
    """Return a graph of nodes that pass a text to each other."""
    graph = make_graph(engine)
    graph.add_output("out", str)
    previous = None
    for name in names:
        inputs = {} if previous else {"text": text}
        node = graph.add(type, name=name, inputs=inputs)
        if previous:
            graph.connect(previous.outputs.text, node.inputs.text)
        previous = node
    graph.connect(previous.outputs.text, graph.outputs.out)
    return graph


def sse(*chunks):
    lines = [": OPENROUTER PROCESSING\n\n"]
    lines += [f"data: {json.dumps(chunk)}\n\n" for chunk in chunks]
    return "".join([*lines, "data: [DONE]\n\n"])


def reply(text="", calls=(), usage=(10, 5), reasoning=None, finish=None):
    """Return the streamed answer of a model."""
    delta = {"role": "assistant"}
    if reasoning:
        delta["reasoning_details"] = reasoning
    chunks = [{"choices": [{"index": 0, "delta": delta}]}]
    chunks += [
        {"choices": [{"index": 0, "delta": {"content": part}}]}
        for part in (text[: len(text) // 2], text[len(text) // 2 :])
        if part
    ]
    for index, (id_, name, arguments) in enumerate(calls):
        half = len(arguments) // 2
        first = {
            "index": index,
            "id": id_,
            "type": "function",
            "function": {"name": name, "arguments": arguments[:half]},
        }
        second = {"index": index, "function": {"arguments": arguments[half:]}}
        chunks += [
            {"choices": [{"index": 0, "delta": {"tool_calls": [part]}}]}
            for part in (first, second)
        ]
    finish = finish or ("tool_calls" if calls else "stop")
    chunks.append({"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]})
    if usage:
        chunks.append(
            {
                "choices": [],
                "usage": {
                    "prompt_tokens": usage[0],
                    "completion_tokens": usage[1],
                    "total_tokens": sum(usage),
                    "cost": 0.5,
                },
            }
        )
    return httpx.Response(
        200, text=sse(*chunks), headers={"content-type": "text/event-stream"}
    )


def models(window=100_000):
    return httpx.Response(
        200,
        json={
            "data": [
                {
                    "id": MODEL,
                    "context_length": window * 2,
                    "top_provider": {"context_length": window},
                }
            ]
        },
    )


def sent(route, index=-1):
    """Return the body of a request that a mocked route received."""
    return json.loads(route.calls[index].request.content)


def all_text(folder):
    """Return the contents of every file below a folder."""
    return "\n".join(
        path.read_bytes().decode("utf-8", "replace")
        for path in folder.rglob("*")
        if path.is_file()
    )


async def events_of(run):
    return [event async for event in run.events()]


def lookup(city: str) -> str:
    """Tool used by the tests."""
    CALLS.append(f"lookup {city}")
    if city == "nowhere":
        raise ValueError("no such city")
    return f"sunny in {city}"


LOOKUP = {
    "name": "lookup",
    "description": "Weather of a city.",
    "parameters": {
        "type": "object",
        "properties": {"city": {"type": "string"}},
        "required": ["city"],
    },
    "function": "helpers:lookup",
    "side_effects": "unsafe",
}


def limit_seven(context):
    """Hook that changes an input."""
    CALLS.append(f"pre {context.node_path}")
    context.set_input("text", "from hook")


async def shout_output(context):
    """Hook that changes an output."""
    CALLS.append(f"post {context.node_path} {context.error is not None}")
    if context.result is not None:
        context.set_output("text", context.result["text"].upper())


def broken_hook(context):
    raise RuntimeError("hook broke")


def hold_lock(path, ready, release, where=None):
    """Hold the lock of a cook graph, in another process."""
    # local imports
    from dotty.adapters.outbound.cook_repository import FileCookRepository
    from dotty.postgres import PostgresStore

    if where:
        dsn, schema, seconds = where
        settings = PostgresStore(dsn, schema=schema, lease_seconds=seconds)
        store = settings.repository(1)
    else:
        store = FileCookRepository(sqlite=False, inline_limit=1)
    store.open_data(path).artifacts.lock()
    ready.set()
    release.wait()


def insert_echo(context):
    """Hook that puts a node before its own."""
    CALLS.append(f"hook {context.node_path}")
    if context.may_insert:
        context.insert_before(
            "text", NodeSpec(name=f"{context.node.name}_before", type="test:echo")
        )


class FakeModel:
    """A provider of models that answers from a list, without any network."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.requests = []

    async def complete(self, request, on_text):
        self.requests.append(request)
        answer = self.replies.pop(0)
        on_text(answer.text)
        return answer

    async def context_window(self, request):
        return 100_000


def cook_until_killed(database, uid, ready):
    """Cook a graph of a Postgres store in another process, stuck at node b."""
    # local imports
    from dotty.postgres import PostgresStore

    async def stop(inputs, context):
        ready.set()
        await asyncio.Event().wait()

    dsn, schema, seconds = database
    CONTROL["b"] = stop
    store = PostgresStore(dsn, schema=schema, lease_seconds=seconds)
    asyncio.run(make_engine(store=store).cook(uid))
