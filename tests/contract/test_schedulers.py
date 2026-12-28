"""The same behavior is expected of every scheduler."""

# system imports
import asyncio
import os
from pathlib import Path

# third-party imports
import pytest

# local imports
from dotty import Graph
from helpers import FakeEnvironment, all_text, events_of, make_engine

LIBRARY = Path(__file__).parents[1] / "fixtures" / "my_library"
TOKEN = "probe-secret-token"  # noqa: S105
FAKE = Path(__file__).parents[1] / "fixtures" / "fake_interpreter.py"


@pytest.fixture(params=["in-process", "out-of-process"])
def scheduler(request):
    return request.param


@pytest.fixture
def engine():
    environment = FakeEnvironment(PROBE_TOKEN=TOKEN, SHOWN="1", HIDDEN="2")
    return make_engine([LIBRARY], environment=environment)


def probe(engine, action, value=None, **more):
    graph = Graph("p", "Probe.", "0.1.0", registry=engine.registry)
    graph.add_output("value", "any")
    node = graph.add(
        "my_library:probe",
        name="probe",
        inputs={"action": action, "value": value},
        **more,
    )
    node.outputs.value > graph.outputs.value
    return graph


async def test_values_logs_and_chunks(engine, folder, scheduler):
    value = {"a": [1, None, "é"], "$file": "x"}
    run = await engine.start(
        probe(engine, "echo", value), scheduler=scheduler, cook_folder=folder
    )
    result = await run.result()
    assert result.outputs == {"value": value}, result.errors
    events = await events_of(run)
    logs = [(e.level, e.message) for e in events if e.type == "node_log"]
    assert logs == [("warning", "one")]
    chunks = [e.value for e in events if e.type == "node_chunk"]
    assert "".join(chunks) == "ab"


async def test_context(engine, folder, scheduler):
    graph = probe(
        engine, "context", category="control", execution={"env": {"MINE": "3"}}
    )
    graph.add_input("start", "any", default=1)
    run = await engine.start(
        graph, scheduler=scheduler, cook_folder=folder, context_options={"a": 1}
    )
    [seen] = (await run.result()).outputs.values()
    assert seen["path"] == "probe" and seen["category"] == "control"
    assert seen["uid"] == run.status("probe").node_uid
    assert seen["parent"] == run.cook_graph.uid
    assert seen["options"] == {"a": 1}
    assert seen["env"] == {"PATH": os.environ["PATH"], "MINE": "3"}


async def test_environment_is_inherited(engine, folder, scheduler):
    inner = probe(engine, "context", execution={"env": {"A": "node"}})
    outer = Graph(
        "o",
        "Outer.",
        "0.1.0",
        registry=engine.registry,
        execution={"env": {"A": "graph", "B": "graph"}, "inherit_env": ["SHOWN"]},
    )
    outer.add_output("value", "any")
    outer.add(inner, name="box").outputs.value > outer.outputs.value
    result = await engine.cook(outer, scheduler=scheduler, cook_folder=folder)
    env = result.outputs["value"]["env"]
    assert (env["A"], env["B"], env["SHOWN"]) == ("node", "graph", "1")
    assert "HIDDEN" not in env and "PROBE_TOKEN" not in env


async def test_services(engine, folder, scheduler):
    result = await engine.cook(
        probe(engine, "service"), scheduler=scheduler, cook_folder=folder
    )
    assert result.outputs == {"value": [[2], [1]]}


async def test_inactive_outputs(engine, folder, scheduler):
    graph = probe(engine, "inactive")
    after = graph.add("my_library:probe", name="after")
    graph.node("probe").outputs.other > after.inputs.value
    after.set_input("action", "echo")
    run = await engine.start(graph, scheduler=scheduler, cook_folder=folder)
    await run.result()
    assert run.status("after").reason == "inactive_branch"


async def test_errors_and_secrets(engine, folder, scheduler):
    run = await engine.start(
        probe(engine, "secret"), scheduler=scheduler, cook_folder=folder
    )
    result = await run.result()
    assert result.errors == {"probe": "probe: ValueError: secret ***"}
    trace = run.status("probe").traceback
    assert "probe.py" in trace and "ValueError: secret ***" in trace
    assert TOKEN not in trace
    assert TOKEN not in all_text(folder) + str(await events_of(run))


async def test_large_values(folder, scheduler):
    environment = FakeEnvironment(PROBE_TOKEN=TOKEN, DOTTY_INLINE_LIMIT="1000")
    engine = make_engine([LIBRARY], environment=environment)
    value = ["x" * 50] * 100
    result = await engine.cook(
        probe(engine, "echo", value), scheduler=scheduler, cook_folder=folder
    )
    assert result.outputs == {"value": value}


async def test_timeouts(engine, folder, scheduler):
    graph = probe(engine, "wait", execution={"timeout_seconds": 0.05})
    result = await engine.cook(graph, scheduler=scheduler, cook_folder=folder)
    assert "Timed out after 0.05 seconds" in result.errors["probe"]


async def test_cancelling(engine, folder, scheduler):
    run = await engine.start(
        probe(engine, "wait"), scheduler=scheduler, cook_folder=folder
    )
    async for event in run.events():
        if event.type == "node_started":
            break
    await run.cancel()
    assert (await run.result()).status == "cancelled"


async def test_the_scheduler_is_not_in_the_cook_key(engine, folder, scheduler):
    first = await engine.cook(
        probe(engine, "pid"), scheduler=scheduler, cook_folder=folder
    )
    other = {"in-process", "out-of-process"} - {scheduler}
    again = await engine.cook(first.cook_path, scheduler=other.pop())
    assert again.outputs == first.outputs
    same = first.outputs["value"] == os.getpid()
    assert same is (scheduler == "in-process")


def shout(engine, text):
    graph = Graph("s", "Shout.", "0.1.0", registry=engine.registry)
    graph.add_output("text", str)
    node = graph.add(
        "my_library:shout",
        name="n",
        inputs={"text": text},
        execution={"interpreters": {"python": str(FAKE)}},
    )
    node.outputs.text > graph.outputs.text
    return graph


@pytest.mark.parametrize(
    ("text", "expected"), [("a b c", "A B C"), ("file", "42"), ("", "")]
)
async def test_protocol(engine, folder, scheduler, text, expected):
    run = await engine.start(
        shout(engine, text), scheduler=scheduler, cook_folder=folder
    )
    result = await run.result()
    assert result.outputs == {"text": expected}, result.errors
    logs = [e.message for e in await events_of(run) if e.type == "node_log"]
    assert set(logs) == {"not json", "counting", "on stderr"}


@pytest.mark.parametrize(
    ("text", "problem"),
    [("error", "cannot shout"), ("exit", "code 4"), ("escape", "outside output_dir")],
)
async def test_protocol_failures(engine, folder, scheduler, text, problem):
    result = await engine.cook(
        shout(engine, text), scheduler=scheduler, cook_folder=folder
    )
    assert problem in result.errors["n"]


async def test_two_results(engine, folder):
    """Only a process that cooks one node is read to its end."""
    result = await engine.cook(shout(engine, "twice"), cook_folder=folder)
    assert "more than one" in result.errors["n"]


async def test_missing_interpreter(engine, folder, scheduler):
    graph = probe(engine, "pid", execution={"interpreters": {"python": "/nope/python"}})
    result = await engine.cook(graph, scheduler=scheduler, cook_folder=folder)
    assert "Cannot start /nope/python" in result.errors["probe"]


async def test_dead_workers_are_replaced(engine, folder):
    graph = probe(engine, "die")
    node = graph.add("my_library:probe", name="next")
    node.set_input("action", "echo")
    run = await engine.start(
        graph, scheduler="out-of-process", cook_folder=folder, max_parallel=1
    )
    result = await run.result()
    assert "code 3" in result.errors["probe"]
    assert run.status("next").status == "cooked"


async def test_workers_are_reused_and_stopped(engine, folder):
    graph = Graph("p", "Probe.", "0.1.0", registry=engine.registry)
    for name in "ab":
        graph.add_output(name, "any")
        node = graph.add("my_library:probe", name=name, inputs={"action": "pid"})
        graph.connect(node.outputs.value, graph.outputs[name])
    result = await engine.cook(
        graph, scheduler="out-of-process", cook_folder=folder, max_parallel=1
    )
    assert result.outputs["a"] == result.outputs["b"] != os.getpid()
    with pytest.raises(ProcessLookupError):
        os.kill(result.outputs["a"], 0)


async def test_blocked_code_is_killed(engine, folder):
    graph = probe(engine, "block", 60, execution={"timeout_seconds": 3})
    async with asyncio.timeout(30):
        result = await engine.cook(
            graph, scheduler="out-of-process", cook_folder=folder
        )
    assert "Timed out" in result.errors["probe"]


async def test_scheduler_precedence(engine, folder):
    """Argument, then node, then parent, then in-process."""

    async def pid_is_ours(node, parent, argument):
        settings = {"scheduler": node} if node else {}
        inner = probe(engine, "pid", execution=settings)
        outer = Graph(
            "o",
            "Outer.",
            "0.1.0",
            registry=engine.registry,
            execution={"scheduler": parent} if parent else {},
        )
        outer.add_output("value", "any")
        outer.add(inner, name="box").outputs.value > outer.outputs.value
        result = await engine.cook(outer, scheduler=argument, cook_folder=folder)
        return result.outputs["value"] == os.getpid()

    inside, outside = "in-process", "out-of-process"
    assert await pid_is_ours(None, None, None)
    assert not await pid_is_ours(None, outside, None)
    assert await pid_is_ours(inside, outside, None)
    assert not await pid_is_ours(inside, None, outside)
