"""What providers may do with the data, and how long runs stay in memory."""

# system imports
import asyncio
import gc
import json
import weakref
from pathlib import Path

# third-party imports
import httpx
import pytest

# local imports
from dotty import NotFoundError
from dotty.adapters.inbound.cli import main
from helpers import CONTROL, LOOKUP, MODEL, chain, make_engine, make_graph, reply

CHAT = "/chat/completions"
STRICT = {"data_collection": "deny", "zdr": True}
VECTORS = httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0]}]})


def rules(route):
    """Return the provider preferences of every request."""
    return [json.loads(c.request.content).get("provider") for c in route.calls]


def ask(engine, type="builtin:inference", **inputs):
    graph = make_graph(engine)
    graph.add_output("text", str)
    node = graph.add(
        type, name="a", inputs={"model": MODEL, "prompt": "question", **inputs}
    )
    node.outputs.text > graph.outputs.text
    return graph


@pytest.mark.parametrize(
    ("inputs", "expected"),
    [
        ({}, None),
        ({"data_collection": "deny"}, {"data_collection": "deny"}),
        ({"zdr": True}, {"zdr": True}),
        (STRICT, STRICT),
    ],
)
async def test_node_options(engine, folder, api, inputs, expected):
    chat = api.post(CHAT).mock(return_value=reply("yes"))
    embed = api.post("/embeddings").mock(return_value=VECTORS)
    graph = ask(engine, **inputs)
    graph.add("builtin:embed-text", name="b", inputs={"texts": ["x"], **inputs})
    result = await engine.cook(graph, cook_folder=folder)
    assert result.status == "cooked", result.errors
    assert rules(chat) == rules(embed) == [expected]


async def test_every_step_of_an_agent_keeps_the_options(engine, folder, api):
    calls = [("1", "lookup", json.dumps({"city": "Paris"}))]
    chat = api.post(CHAT).mock(side_effect=[reply(calls=calls), reply("done")])
    graph = ask(engine, "builtin:agent-loop", tools=[LOOKUP], **STRICT)
    result = await engine.cook(graph, cook_folder=folder)
    assert result.outputs == {"text": "done"}, result.errors
    assert rules(chat) == [STRICT, STRICT]


async def test_the_agent_after_an_inference_keeps_the_options(engine, folder, api):
    calls = [("1", "lookup", json.dumps({"city": "Paris"}))]
    chat = api.post(CHAT).mock(side_effect=[reply(calls=calls), reply("done")])
    graph = ask(engine, tools=[LOOKUP], **STRICT)
    after = graph.add("builtin:post-inference", name="after")
    graph.connect(graph.node("a").outputs.response, after.inputs.response)
    result = await engine.cook(graph, cook_folder=folder)
    assert result.status == "cooked", result.errors
    assert rules(chat) == [STRICT, STRICT]


async def test_summaries_keep_the_options(engine, folder, api):
    chat = api.post(CHAT).mock(side_effect=[reply("summary"), reply("done")])
    graph = ask(engine, window=2000, **STRICT)
    graph.add_input("history", "list[message]")
    graph.connect(graph.inputs.history, graph.node("a").inputs.messages)
    old = [{"role": "user", "content": "x" * 400} for _ in range(30)]
    result = await engine.cook(graph, inputs={"history": old}, cook_folder=folder)
    assert result.outputs == {"text": "done"}, result.errors
    assert rules(chat) == [STRICT, STRICT]


@pytest.mark.parametrize("scheduler", ["in-process", "out-of-process"])
async def test_a_run_protects_nodes_that_ask_nothing(engine, folder, api, scheduler):
    chat = api.post(CHAT).mock(return_value=reply("yes"))
    embed = api.post("/embeddings").mock(return_value=VECTORS)
    helpers = str(Path(__file__).parents[1])
    graph = make_graph(engine, execution={"env": {"PYTHONPATH": helpers}})
    graph.add("test:careless", name="a", inputs={"text": "hello"})
    result = await engine.cook(graph, cook_folder=folder, scheduler=scheduler, **STRICT)
    assert result.status == "cooked", result.errors
    assert rules(chat) == rules(embed) == [STRICT]


async def test_a_node_cannot_weaken_its_run(engine, folder, api):
    chat = api.post(CHAT).mock(return_value=reply("yes"))
    graph = ask(engine, data_collection="allow", zdr=True)
    await engine.cook(graph, cook_folder=folder, data_collection="deny", zdr=False)
    assert rules(chat) == [STRICT]


async def test_resuming_keeps_the_options(engine, folder, api):
    chat = api.post(CHAT).mock(return_value=reply("yes"))
    first = await engine.cook(ask(engine), cook_folder=folder, **STRICT)
    await engine.cook(first.cook_path, recook=["a"])
    await engine.cook(first.cook_path, recook=["a"], zdr=False)
    await engine.cook(first.cook_path, recook=["a"])
    deny = {"data_collection": "deny"}
    assert rules(chat) == [STRICT, STRICT, deny, deny]


async def test_no_provider_accepts(engine, folder, api):
    error = httpx.Response(404, json={"error": {"message": "No endpoints found"}})
    api.post(CHAT).mock(return_value=error)
    result = await engine.cook(ask(engine), cook_folder=folder, **STRICT)
    assert "provider that accepts" in result.errors["a"]


def test_cli_options(folder, tmp_path):
    design = tmp_path / "design.json"
    design.write_text(make_graph(make_engine()).to_json())
    command = ["cook", str(design), "--cook-folder", str(folder)]
    assert main([*command, "--data-collection", "deny", "--zdr"]) == 0
    [path] = folder.glob("*.json")
    cook = json.loads(path.read_text())["cook"]
    assert cook["data_collection"] == "deny" and cook["zdr"] is True


async def test_finished_runs_are_released(engine, folder):
    run = await engine.start(chain(engine, "a", text="private"), cook_folder=folder)
    assert engine.service.get(run.run_id) is run
    result = await run.result()
    assert engine.service.runs == {}
    with pytest.raises(NotFoundError, match="released"):
        engine.service.get(run.run_id)
    # The caller can still use it, and nothing else keeps it.
    assert run.status().status == "cooked" and result.outputs == {"out": "private"}
    assert [event async for event in run.events()]
    watched = weakref.ref(run)
    del run, result
    await asyncio.sleep(0)
    gc.collect()
    assert watched() is None


async def test_failed_and_cancelled_runs_are_released(engine, folder):
    def fail(inputs, context):
        raise ValueError("no")

    async def wait(inputs, context):
        await asyncio.Event().wait()

    CONTROL.update(a=fail, b=wait)
    assert (await engine.cook(chain(engine, "a"), cook_folder=folder)).errors
    run = await engine.start(chain(engine, "b"), cook_folder=folder)
    assert list(engine.service.runs) == [run.run_id]
    await engine.service.close()
    assert run.status().status == "cancelled" and engine.service.runs == {}


async def test_some_finished_runs_can_be_kept(engine, folder):
    engine.service.keep_finished = 2
    runs = [
        await engine.start(chain(engine, "a"), cook_folder=folder) for _ in range(3)
    ]
    for run in runs:
        await run.result()
    assert list(engine.service.runs) == [run.run_id for run in runs[1:]]
