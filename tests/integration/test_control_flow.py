# system imports
import asyncio
import json

# third-party imports
import pytest

# local imports
from dotty import GraphValidationError
from dotty.domain.identity import child_uid
from helpers import CALLS, CONTROL, chain, events_of, make_graph


def loop_graph(engine, **inputs):
    """Return a graph whose loop echoes each item."""
    body = make_graph(engine, "body")
    body.add_input("item", str)
    body.add_output("text", str)
    echo = body.add("test:echo", name="echo")
    body.inputs.item > echo.inputs.text
    echo.outputs.text > body.outputs.text
    graph = make_graph(engine)
    graph.add_output("out", list[str])
    loop = graph.add(
        "builtin:for-each",
        name="loop",
        body=body,
        inputs={"items": ["a", "b", "c"], **inputs},
    )
    loop.outputs.text > graph.outputs.out
    return graph


async def test_for_each(engine, folder):
    run = await engine.start(loop_graph(engine), cook_folder=folder)
    result = await run.result()
    assert result.outputs == {"out": ["a", "b", "c"]}
    loop = run.status("loop").node_uid
    assert loop == child_uid(run.cook_graph.uid, "loop")
    uids = [run.status(f"loop/{i}/echo").node_uid for i in range(3)]
    assert uids == [child_uid(child_uid(loop, str(i)), "echo") for i in range(3)]
    assert len(set(uids)) == 3
    CALLS.clear()
    run = await engine.start(result.cook_path, recook=["loop/1/echo"])
    assert (await run.result()).outputs == result.outputs
    assert CALLS == ["loop/1/echo"]


async def test_uids_differ_between_loops(engine, folder):
    graph = make_graph(engine)
    inner = loop_graph(engine)
    graph.add(inner, name="one")
    graph.add(inner, name="two")
    run = await engine.start(graph, cook_folder=folder)
    await run.result()
    record = run.status()
    echoes = [u for u, n in record.nodes.items() if n.type == "test:echo"]
    assert len(echoes) == 6


async def test_for_each_one_by_one(engine, folder):
    running = 0

    async def alone(inputs, context):
        nonlocal running
        running += 1
        assert running == 1
        await asyncio.sleep(0)
        running -= 1

    CONTROL.update({f"loop/{i}/echo": alone for i in range(3)})
    graph = loop_graph(engine, sequential=True)
    result = await engine.cook(graph, cook_folder=folder)
    assert result.outputs == {"out": ["a", "b", "c"]}
    assert CALLS == [f"loop/{i}/echo" for i in range(3)]


async def test_for_each_without_items(engine, folder):
    graph = loop_graph(engine, items=[])
    result = await engine.cook(graph, cook_folder=folder)
    assert result.outputs == {"out": []}


async def test_inactive_iterations_are_left_out(engine, folder):
    body = make_graph(engine, "body")
    body.add_input("item", int)
    body.add_output("kept", "any")
    test = body.add(
        "builtin:condition",
        name="test",
        inputs={"operator": "greater_than", "operand": 1},
    )
    body.inputs.item > test.inputs.value
    test.outputs.when_true > body.outputs.kept
    graph = make_graph(engine)
    graph.add_output("out", "list[any]")
    loop = graph.add(
        "builtin:for-each", name="loop", body=body, inputs={"items": [1, 2, 3]}
    )
    loop.outputs.kept > graph.outputs.out
    result = await engine.cook(graph, cook_folder=folder)
    assert result.outputs == {"out": [2, 3]}


async def test_items_are_never_resolved(engine, folder):
    text = "${ENV_VAR.OPENROUTER_API_KEY}"
    graph = make_graph(engine)
    graph.add_input("items", list[str])
    graph.add_output("out", list[str])
    loop = graph.add(loop_graph(engine), name="unused").spec
    body = loop.body.node("loop").body
    node = graph.add("builtin:for-each", name="loop", body=body)
    graph.inputs.items > node.inputs.items
    node.outputs.text > graph.outputs.out
    result = await engine.cook(graph, inputs={"items": [text]}, cook_folder=folder)
    assert result.outputs == {"out": [text]}


async def test_target_inside_a_loop(engine, folder):
    run = await engine.start(
        loop_graph(engine), target="loop/1/echo", cook_folder=folder
    )
    await run.result()
    assert CALLS == ["loop/1/echo"]


@pytest.mark.parametrize(
    ("value", "operator", "operand", "expected"),
    [
        (1, "equals", 1, True),
        (1, "not_equals", 1, False),
        (0.9, "greater_than", 0.8, True),
        (1, "less_than", 0, False),
        ("hello", "contains", "ell", True),
        ("hello", "matches", "^h.*o$", True),
        ([], "is_empty", None, True),
        (True, "is_true", None, True),
        ("yes", "is_true", None, False),
    ],
)
async def test_condition(engine, folder, value, operator, operand, expected):
    graph = make_graph(engine)
    test = graph.add(
        "builtin:condition",
        name="test",
        inputs={"value": value, "operator": operator, "operand": operand},
    )
    for port in ("when_true", "when_false"):
        node = graph.add("builtin:condition", name=port)
        node.set_input("operator", "is_empty")
        graph.connect(test.outputs[port], node.inputs.value)
    run = await engine.start(graph, cook_folder=folder)
    await run.result()
    taken = "when_true" if expected else "when_false"
    other = "when_false" if expected else "when_true"
    assert run.status(taken).status == "cooked"
    assert run.status(other).status == "skipped"
    assert run.status(other).reason == "inactive_branch"


async def test_branches_rejoin(engine, folder):
    graph = make_graph(engine)
    graph.add_output("out", str)
    test = graph.add(
        "builtin:condition",
        name="test",
        inputs={"value": "v", "operator": "equals", "operand": "v"},
    )
    yes = graph.add("test:echo", name="yes")
    no = graph.add("test:echo", name="no")
    merge = graph.add("builtin:merge-texts", name="merge")
    test.outputs.when_true > yes.inputs.text
    test.outputs.when_false > no.inputs.text
    yes.outputs.text > merge.inputs.texts
    no.outputs.text > merge.inputs.texts
    merge.outputs.text > graph.outputs.out
    result = await engine.cook(graph, cook_folder=folder)
    assert result.outputs == {"out": "v"} and CALLS == ["yes"]


async def test_condition_errors(engine, folder):
    graph = make_graph(engine)
    inputs = {"value": "a", "operator": "greater_than", "operand": 1}
    graph.add("builtin:condition", name="test", inputs=inputs)
    result = await engine.cook(graph, cook_folder=folder)
    assert "TypeError" in result.errors["test"]
    with pytest.raises(GraphValidationError, match="operator"):
        graph.add("builtin:condition", name="x", inputs={"operator": "eval"})


def grown(engine):
    graph = make_graph(engine)
    graph.add_output("out", str)
    grow = graph.add("test:grow", name="grow", inputs={"text": "seed"})
    after = graph.add("test:echo", name="after")
    grow.outputs.text > after.inputs.text
    after.outputs.text > graph.outputs.out
    return graph


async def test_generators_add_nodes(engine, folder):
    run = await engine.start(grown(engine), cook_folder=folder)
    result = await run.result()
    assert result.outputs == {"out": "seed grown"}
    assert CALLS == ["grow", "grow_more", "after"]
    generated = run.graph.node("grow_more").spec
    assert generated.generated_by == "grow"
    stored = json.loads(result.cook_path.read_text())
    assert "grow_more" in [node["name"] for node in stored["nodes"]]
    added = [e for e in await events_of(run) if e.type == "nodes_added"]
    assert added[0].forwards == {"text": "grow_more.outputs.text"}
    CALLS.clear()
    run = await engine.start(result.cook_path)
    again = await run.result()
    assert again.outputs == result.outputs and CALLS == []
    assert run.status("grow_more").from_cache
    await engine.cook(result.cook_path, recook=["grow"])
    assert CALLS == ["grow"]


async def test_generators_inside_nested_graphs(engine, folder):
    graph = make_graph(engine)
    graph.add_output("out", str)
    box = graph.add(grown(engine), name="box")
    box.outputs.out > graph.outputs.out
    result = await engine.cook(graph, cook_folder=folder)
    assert result.outputs == {"out": "seed grown"}
    stored = json.loads(result.cook_path.read_text())
    names = [node["name"] for node in stored["nodes"][0]["body"]["nodes"]]
    assert "grow_more" in names
    CALLS.clear()
    assert (await engine.cook(result.cook_path)).outputs == result.outputs
    assert CALLS == []


@pytest.mark.parametrize(
    ("patch", "problem"),
    [
        ({"nodes": [{"name": "x", "type": "test:echo"}]}, "must be named"),
        ({"nodes": [{"name": "grow_a", "type": "nope:x"}]}, "Unknown node type"),
        (
            {"nodes": [{"name": "grow_a", "type": "test:echo"}] * 2},
            "name of another node",
        ),
        (
            {
                "nodes": [{"name": "grow_a", "type": "test:echo"}],
                "edges": [
                    {"source": "after.outputs.text", "target": "grow_a.inputs.text"}
                ],
            },
            "must start from",
        ),
        ({"forwards": {"text": "after.outputs.text"}}, "Forward"),
    ],
)
async def test_bad_patches_fail_the_generator(engine, folder, patch, problem):
    CONTROL["patch"] = patch
    run = await engine.start(grown(engine), cook_folder=folder)
    result = await run.result()
    assert problem in result.errors["grow"]
    assert run.status("after").reason == "upstream_failed"
    assert len(run.graph.nodes) == 2


async def test_generated_literals_are_never_resolved(engine, folder):
    text = "${ENV_VAR.OPENROUTER_API_KEY}"
    CONTROL["patch"] = {
        "nodes": [{"name": "grow_a", "type": "test:echo", "inputs": {"text": text}}],
        "forwards": {"text": "grow_a.outputs.text"},
    }
    result = await engine.cook(grown(engine), cook_folder=folder)
    assert result.outputs == {"out": text}


async def test_failure_inside_a_container(engine, folder):
    def fail(inputs, context):
        raise ValueError("no")

    CONTROL["box/b"] = fail
    graph = make_graph(engine)
    graph.add_output("out", str)
    box = graph.add(chain(engine, "a", "b"), name="box")
    box.outputs.out > graph.outputs.out
    run = await engine.start(graph, cook_folder=folder)
    result = await run.result()
    assert run.status("box").status == "failed"
    assert "box/b" in result.errors["box"]


async def test_a_node_feeds_a_nested_graph(engine, folder):
    child = make_graph(engine, "child")
    child.add_input("text", str)
    child.add_output("text", str)
    echo = child.add("test:echo", name="echo")
    child.inputs.text > echo.inputs.text
    echo.outputs.text > child.outputs.text
    graph = make_graph(engine)
    graph.add_output("out", str)
    first = graph.add("test:echo", name="first", inputs={"text": "hello"})
    nested = graph.add(child, name="nested")
    first.outputs.text > nested.inputs.text
    nested.outputs.text > graph.outputs.out
    result = await engine.cook(graph, cook_folder=folder)
    assert result.outputs == {"out": "hello"}
    assert CALLS == ["first", "nested/echo"]
    CALLS.clear()
    assert (await engine.cook(result.cook_path)).outputs == result.outputs
    assert CALLS == []


async def test_a_node_feeds_the_items_of_a_loop(engine, folder):
    graph = make_graph(engine)
    graph.add_output("out", list[str])
    body = loop_graph(engine).spec.body.nodes[0].body
    items = {"items": ["a", "b"]}
    first = graph.add("builtin:for-each", name="first", body=body, inputs=items)
    second = graph.add("builtin:for-each", name="second", body=body)
    first.outputs.text > second.inputs.items
    second.outputs.text > graph.outputs.out
    result = await engine.cook(graph, cook_folder=folder)
    assert result.outputs == {"out": ["a", "b"]}
    assert len(CALLS) == 4


@pytest.mark.parametrize(
    ("name", "value", "expected"),
    [
        ("items", "abc", "items"),
        ("sequential", "maybe", "sequential"),
        ("items", ["x", 1], "items"),
    ],
)
async def test_options_of_the_wrong_type(engine, folder, name, value, expected):
    graph = loop_graph(engine, **{name: "${CONTEXT_OPTIONS.value}"})
    result = await engine.cook(
        graph, cook_folder=folder, context_options={"value": value}
    )
    assert result.status == "failed" and not CALLS
    assert result.errors["loop"].startswith("loop: ")
    assert f"input '{expected}'" in result.errors["loop"]


async def test_a_text_that_says_false_is_false(engine, folder):
    together = asyncio.Event()
    waiting = set()

    async def meet(inputs, context):
        waiting.add(inputs.text)
        if len(waiting) == 3:
            together.set()
        async with asyncio.timeout(5):
            await together.wait()

    CONTROL.update({f"loop/{i}/echo": meet for i in range(3)})
    graph = loop_graph(engine, sequential="${CONTEXT_OPTIONS.value}")
    result = await engine.cook(
        graph, cook_folder=folder, context_options={"value": "false"}
    )
    assert result.outputs == {"out": ["a", "b", "c"]}, result.errors


async def test_for_each_passes_on_several_edges(engine, folder):
    body = make_graph(engine, "body")
    body.add_input("item", str)
    body.add_input("extras", list[str], multiple=True)
    body.add_output("extras", list[str])
    body.add_output("text", str)
    body.inputs.extras > body.outputs.extras
    # The dynamic variables of a loop are still those of an author.
    word = body.add(
        "test:echo", name="word", inputs={"text": "${CONTEXT_OPTIONS.word}"}
    )
    word.outputs.text > body.outputs.text
    graph = make_graph(engine)
    graph.add_output("out", "any")
    graph.add_output("words", list[str])
    loop = graph.add(
        "builtin:for-each", name="loop", body=body, inputs={"items": ["x", "y"]}
    )
    for name in "ab":
        node = graph.add("test:echo", name=name, inputs={"text": name})
        node.outputs.text > loop.inputs.extras
    loop.outputs.extras > graph.outputs.out
    loop.outputs.text > graph.outputs.words
    result = await engine.cook(
        graph, cook_folder=folder, context_options={"word": "hi"}
    )
    assert result.outputs == {"out": [["a", "b"], ["a", "b"]], "words": ["hi", "hi"]}
