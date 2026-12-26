"""Adding nodes to a graph that already cooked, and seeing it again later."""

# system imports
import json
import re
from datetime import timedelta
from pathlib import Path

# third-party imports
import httpx
import pytest

# local imports
from dotty import GraphValidationError
from dotty.adapters.inbound.http import create_app
from helpers import (
    CALLS,
    CONTROL,
    KEY,
    MODEL,
    FakeClock,
    FakeEnvironment,
    chain,
    make_engine,
    make_graph,
    reply,
    sent,
)

INLINE = "DOTTY_ALLOW_INLINE_GRAPHS"


@pytest.fixture(params=["filesystem", "sqlite"])
def make_client(request, folder):
    """Return a function that starts a server, as after a restart."""
    environment = FakeEnvironment(
        DOTTY_COOK_FOLDER=str(folder), OPENROUTER_API_KEY=KEY, **{INLINE: "1"}
    )

    clock = FakeClock()

    def make():
        engine = make_engine(environment=environment, store=request.param, clock=clock)
        app = create_app(engine.service, environment)
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://localhost"
        )
        client.engine, client.environment = engine, environment
        client.clock = clock
        return client

    return make


async def cook(client, graph=None, **body):
    """Cook, and return the answer and whether each node came from the cache."""
    if graph is not None:
        body["graph"] = json.loads(graph.to_json())
    client.clock.time += timedelta(seconds=1)
    answer = await client.post("/runs", json=body)
    assert answer.status_code == 202, answer.text
    run = answer.json()
    text = (await client.get(f"/runs/{run['run_id']}/events")).text
    events = [json.loads(line[6:]) for line in re.findall("data: .*", text)]
    ended = [event for event in events if event["type"] == "node_finished"]
    return run, {event["node_path"]: event["from_cache"] for event in ended}


async def test_nodes_added_to_a_cook_graph(engine, folder):
    cook_graph = engine.prepare(chain(engine, "a", "b"), cook_folder=folder)
    await engine.cook(cook_graph)
    CALLS.clear()
    graph = cook_graph.graph
    added = graph.add("test:echo", name="c")
    graph.connect(graph.node("b").outputs.text, added.inputs.text)
    run = await engine.start(cook_graph)
    assert (await run.result()).status == "cooked"
    assert CALLS == ["c"]
    assert run.status("a").from_cache and not run.status("c").from_cache


async def test_replacing_the_design_of_a_cook_graph(engine, folder):
    design = chain(engine, "a", "b")
    cook_graph = engine.prepare(design, cook_folder=folder)
    first = await engine.cook(cook_graph)
    uid = cook_graph.uid
    CALLS.clear()
    cook_graph.replace_design(chain(engine, "a", "b", "c"))
    result = await engine.cook(cook_graph)
    assert CALLS == ["c"] and cook_graph.uid == uid
    assert result.cook_path == first.cook_path
    CALLS.clear()
    cook_graph.replace_design(chain(engine, "a", "b", "c", text="new"))
    assert (await engine.cook(cook_graph)).outputs == {"out": "new"}
    assert CALLS == ["a", "b", "c"]
    # Going back finds the first results.
    CALLS.clear()
    cook_graph.replace_design(design)
    assert (await engine.cook(cook_graph)).outputs == {"out": "hello"}
    assert CALLS == []


async def test_replacing_a_design_keeps_the_inputs_that_still_fit(engine, folder):
    def make(**inputs):
        graph = make_graph(engine)
        for name, kind in inputs.items():
            graph.add_input(name, kind)
        if inputs["b"] is int:
            graph.inputs.b > graph.add("test:repeat", name="needs").inputs.times
        return graph

    cook_graph = engine.prepare(
        make(a=str, b=str, c=str),
        inputs={"a": "1", "b": "2", "c": "3"},
        cook_folder=folder,
    )
    cook_graph.replace_design(make(a=str, b=int))
    assert cook_graph.info.inputs == {"a": "1"}
    with pytest.raises(GraphValidationError, match="'b' is required"):
        await engine.cook(cook_graph)
    cook = json.loads(cook_graph.path.read_text())
    assert set(cook["inputs"]) == {"a", "b", "c"}, "an error changes no file"


async def test_a_generator_is_not_repeated_by_new_nodes(engine, folder):
    graph = make_graph(engine)
    graph.add("test:grow", name="grow", inputs={"text": "x"})
    cook_graph = engine.prepare(graph, cook_folder=folder)
    await engine.cook(cook_graph)
    CALLS.clear()
    after = graph.add("test:echo", name="after")
    graph.connect(graph.node("grow").outputs.text, after.inputs.text)
    cook_graph.replace_design(graph)
    run = await engine.start(cook_graph)
    assert (await run.result()).status == "cooked"
    assert CALLS == ["after"]


async def test_http_continues_a_cook_graph(make_client):
    async with make_client() as client:
        engine = client.engine
        first, cooked = await cook(client, chain(engine, "a", "b"))
        assert cooked == {"a": False, "b": False}
        longer = chain(engine, "a", "b", "c")
        second, cooked = await cook(client, longer, cook=first["cook_uid"])
        assert second["cook_uid"] == first["cook_uid"]
        assert cooked == {"a": True, "b": True, "c": False}
        # One node only: those that are not needed keep their results.
        longest = chain(engine, "a", "b", "c", "d")
        run, cooked = await cook(client, longest, cook=first["cook_uid"], target="d")
        assert cooked == {"a": True, "b": True, "c": True, "d": False}
        graph = (await client.get(f"/runs/{run['run_id']}/graph")).json()
        assert graph["uid"] == first["cook_uid"] and len(graph["nodes"]) == 4


async def test_http_continues_with_the_arguments_of_the_request(make_client):
    async with make_client() as client:
        graph = make_graph(client.engine)
        graph.add_input("count", int, default=1)
        graph.add_output("count", int)
        graph.inputs.count > graph.outputs.count
        first, _ = await cook(client, graph, inputs={"count": 5}, scheduler=None)

        async def outputs(**more):
            run, _ = await cook(client, graph, cook=first["cook_uid"], **more)
            answer = await client.get(f"/runs/{run['run_id']}")
            return answer.json()["outputs"]

        assert await outputs() == {"count": 5}
        assert await outputs(inputs={}) == {"count": 1}, "it is back to its default"


async def test_http_refuses_to_continue(make_client):
    async with make_client() as client:
        graph = json.loads(chain(client.engine, "a").to_json())
        body = {"graph": graph, "cook": "nope"}
        assert (await client.post("/runs", json=body)).status_code == 404
        first, _ = await cook(client, chain(client.engine, "a"))
        body["cook"] = first["cook_uid"]
        client.environment.values[INLINE] = "0"
        assert (await client.post("/runs", json=body)).status_code == 403
        assert (await client.get("/cooks")).status_code == 403


async def test_a_discussion_goes_on(make_client, api):
    route = api.post("/chat/completions")
    route.mock(side_effect=[reply("Paris."), reply("2 million.")])

    def discussion(engine, *prompts):
        graph = make_graph(engine)
        previous = None
        for number, prompt in enumerate(prompts):
            node = graph.add(
                "builtin:agent-loop",
                name=f"turn_{number}",
                inputs={"model": MODEL, "prompt": prompt},
            )
            if previous:
                graph.connect(previous.outputs.messages, node.inputs.messages)
            previous = node
        return graph

    async with make_client() as client:
        graph = discussion(client.engine, "Capital of France?")
        first, _ = await cook(client, graph)
        assert route.call_count == 1
    # The discussion goes on after the server restarted.
    async with make_client() as client:
        graph = discussion(client.engine, "Capital of France?", "How many people?")
        run, cooked = await cook(client, graph, cook=first["cook_uid"])
        assert route.call_count == 2, "the first turn is not asked again"
        assert cooked["turn_0/0/inference"] and not cooked["turn_1/0/inference"]
        roles = [(item["role"], item["content"]) for item in sent(route)["messages"]]
        assert roles == [
            ("user", "Capital of France?"),
            ("assistant", "Paris."),
            ("user", "How many people?"),
        ]
        usage = (await client.get(f"/runs/{run['run_id']}/usage")).json()
        assert usage["spent"]["total"]["cost"] == 0.5


async def test_past_cooks_are_shown_after_a_restart(make_client):
    async with make_client() as client:
        first, _ = await cook(client, chain(client.engine, "a", "b"))
        path = f"/runs/{first['run_id']}"
        parts = ["", "/nodes", "/nodes/a", "/usage", "/graph", "/events"]
        before = [(await client.get(f"{path}{part}")).text for part in parts]
        await cook(client, chain(client.engine, "z"))
    async with make_client() as client:
        cooks = (await client.get("/cooks")).json()
        assert len(cooks) == 2
        [found] = [item for item in cooks if item["cook_uid"] == first["cook_uid"]]
        assert found["run_id"] == first["run_id"] and found["status"] == "cooked"
        assert found["name"] == "g" and found["file"].startswith("g-cook-")
        file = Path(found["path"])
        assert file.is_absolute() and file.name == found["file"]
        one = await client.get(f"/cooks/{first['cook_uid']}")
        assert one.json() == found
        after = [(await client.get(f"{path}{part}")).text for part in parts]
        assert after == before
        node = json.loads(after[2])
        record = await client.get(f"{path}/artifacts/{node['cook_id']}")
        assert record.json()["outputs"] == {"text": "hello"}
        last = await client.get(f"{path}/events", headers={"Last-Event-ID": "3"})
        assert last.text.startswith("id: 4\n")
        for wrong in ("nope", first["cook_uid"], "..%2F..%2Fx"):
            assert (await client.get(f"/runs/{wrong}")).status_code == 404
            assert (await client.get(f"/runs/{wrong}/nodes")).status_code == 404
        assert (await client.get("/cooks/nope")).status_code == 404


async def test_a_past_run_shows_the_graph_as_it_is_now(make_client):
    async with make_client() as client:
        first, _ = await cook(client, chain(client.engine, "a"))
    async with make_client() as client:
        path = f"/runs/{first['run_id']}/graph"
        assert len((await client.get(path)).json()["nodes"]) == 1
        longer = chain(client.engine, "a", "b")
        second, _ = await cook(client, longer, cook=first["cook_uid"])
        assert len((await client.get(path)).json()["nodes"]) == 2
        [found] = (await client.get("/cooks")).json()
        assert found["run_id"] == second["run_id"]


async def test_a_cook_that_never_finished_a_run(make_client, folder):
    async with make_client() as client:
        cook_graph = client.engine.prepare(
            chain(client.engine, "a"), cook_folder=folder
        )
        (folder / "broken.json").write_text("{")
        (folder / "design.json").write_text(chain(client.engine, "a").to_json())
        [found] = (await client.get("/cooks")).json()
        assert found["cook_uid"] == cook_graph.uid
        assert found["run_id"] is None and found["status"] is None
        graph = await client.get(f"/cooks/{cook_graph.uid}/graph")
        assert graph.json()["uid"] == cook_graph.uid


async def test_a_failed_turn_cooks_again(make_client):
    def fail(inputs, context):
        raise ValueError("no")

    CONTROL["b"] = fail
    async with make_client() as client:
        first, _ = await cook(client, chain(client.engine, "a", "b"))
        [found] = (await client.get("/cooks")).json()
        assert found["status"] == "failed"
        CONTROL.clear()
        CALLS.clear()
        longer = chain(client.engine, "a", "b", "c")
        await cook(client, longer, cook=first["cook_uid"])
        assert CALLS == ["b", "c"]
