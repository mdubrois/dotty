"""The python-code node: its ports, its code and what it refuses."""

# system imports
import json
import sys

# third-party imports
import pytest

# local imports
from dotty import AesGcmCipher, GraphValidationError, load_graph
from helpers import FakeEnvironment, events_of, make_engine, make_graph

DOUBLE = 'outputs["result"] = inputs["number"] * 2'
PORTS = {"inputs": {"number": {"type": "int"}}, "outputs": {"result": {"type": "int"}}}


@pytest.fixture(params=["in-process", "out-of-process"])
def scheduler(request):
    return request.param


@pytest.fixture
def engine():
    return make_engine(environment=FakeEnvironment(API_TOKEN="tok3n"))  # noqa: S106


def code_graph(engine, code=DOUBLE, ports=PORTS, **inputs):
    graph = make_graph(engine)
    graph.add_output("out", "any")
    node = graph.add(
        "builtin:python-code",
        name="node",
        inputs={"code": code, "number": 21, **inputs},
        ports=ports,
    )
    node.outputs.result > graph.outputs.out
    return graph


async def test_code_reads_inputs_and_sets_outputs(engine, folder, scheduler):
    result = await engine.cook(
        code_graph(engine), cook_folder=folder, scheduler=scheduler
    )
    assert (result.status, result.outputs) == ("cooked", {"out": 42})


async def test_inputs_come_from_edges(engine, folder):
    graph = make_graph(engine)
    graph.add_input("start", int)
    graph.add_output("out", "any")
    node = graph.add(
        "builtin:python-code", name="node", inputs={"code": DOUBLE}, ports=PORTS
    )
    graph.inputs.start > node.inputs.number
    node.outputs.result > graph.outputs.out
    result = await engine.cook(graph, inputs={"start": 4}, cook_folder=folder)
    assert result.outputs == {"out": 8}


async def test_dynamic_variables_in_code_are_left_alone(engine, folder):
    code = 'print("hello ${name}")\noutputs["result"] = len("${ENV_VAR.API_TOKEN}")'
    run = await engine.start(code_graph(engine, code), cook_folder=folder)
    result = await run.result()
    assert result.outputs == {"out": len("${ENV_VAR.API_TOKEN}")}
    messages = [
        event.message for event in await events_of(run) if event.type == "node_log"
    ]
    assert "hello ${name}" in messages


async def test_code_sees_only_the_environment_of_the_node(engine, folder):
    code = 'import os\noutputs["result"] = "API_TOKEN" in os.environ'
    ports = {**PORTS, "outputs": {"result": {"type": "bool"}}}
    result = await engine.cook(code_graph(engine, code, ports), cook_folder=folder)
    assert result.outputs == {"out": False}


@pytest.mark.parametrize(
    ("code", "message"),
    [
        ("x = 1\nraise ValueError('broken')", "ValueError: broken (line 2)"),
        ("x = (", "SyntaxError"),
        ("pass", "No value was given to the outputs ['result']"),
        ('outputs["result"] = 1\noutputs["more"] = 2', "no output ['more']"),
        ('outputs["result"] = "many"', "valid integer"),
        ('outputs["result"] = object()', "not JSON serializable"),
        ("import sys\nsys.exit(3)", "SystemExit"),
    ],
)
async def test_wrong_code_fails_the_node(engine, folder, code, message):
    result = await engine.cook(code_graph(engine, code), cook_folder=folder)
    assert result.status == "failed"
    assert message in str(result.errors)


async def test_wrong_input_type_fails_the_node(engine, folder):
    graph = make_graph(engine)
    graph.add_input("start", "any")
    graph.add_output("out", "any")
    node = graph.add(
        "builtin:python-code", name="node", inputs={"code": DOUBLE}, ports=PORTS
    )
    graph.inputs.start > node.inputs.number
    node.outputs.result > graph.outputs.out
    result = await engine.cook(graph, inputs={"start": "x"}, cook_folder=folder)
    assert result.status == "failed"


async def test_no_edge_can_write_the_code(engine):
    graph = make_graph(engine)
    graph.add_input("code", str)
    node = graph.add("builtin:python-code", name="node", ports=PORTS)
    with pytest.raises(Exception, match="takes no edge"):
        graph.inputs.code > node.inputs.code


@pytest.mark.parametrize(
    ("ports", "message"),
    [
        ({"inputs": {"code": {"type": "str"}}}, "already has a port 'code'"),
        ({"inputs": {"Bad": {"type": "str"}}}, "must be snake_case"),
        ({"outputs": {"key": {"type": "secret"}}}, "can be secrets"),
    ],
)
async def test_wrong_ports_are_refused(engine, ports, message):
    graph = make_graph(engine)
    graph.add("builtin:python-code", name="node", inputs={"code": ""}, ports=ports)
    with pytest.raises(GraphValidationError, match=message):
        graph.validate()


async def test_other_nodes_take_no_ports(engine):
    graph = make_graph(engine)
    graph.add("builtin:text-node", name="node", inputs={"text": "a"}, ports=PORTS)
    with pytest.raises(GraphValidationError, match="does not take its own ports"):
        graph.validate()


async def test_adding_an_output_cooks_the_node_again(engine, folder):
    graph = code_graph(engine, 'outputs["result"] = 1\noutputs["other"] = 2', PORTS)
    cook_graph = engine.prepare(graph, cook_folder=folder)
    first = await engine.cook(cook_graph)
    assert first.status == "failed"
    cook_graph = engine.prepare(
        code_graph(
            engine,
            "outputs.update(result=1, other=2)",
            {**PORTS, "outputs": {"result": {"type": "int"}, "other": {"type": "int"}}},
        ),
        cook_folder=folder,
    )
    assert (await engine.cook(cook_graph)).status == "cooked"


async def test_an_encrypted_cook_refuses_the_code(engine, folder):
    result = await engine.cook(
        code_graph(engine), cook_folder=folder, cipher=AesGcmCipher(b"0" * 32)
    )
    assert result.status == "failed"
    assert "encrypted" in str(result.errors)


async def test_appearance_and_groups_round_trip(engine, folder):
    graph = code_graph(engine)
    data = json.loads(graph.to_json())
    data["nodes"][0]["color"] = "#aa00ff"
    data["groups"] = [
        {"name": "Maths", "description": "Sums", "color": "#112233", "nodes": ["node"]}
    ]
    data["positions"] = {"graph.inputs": [0, -20], "node": [336, 40]}
    path = folder.parent / "grouped.json"
    path.write_text(json.dumps(data))
    loaded = json.loads(load_graph(path, registry=engine.registry)[0].to_json())
    assert loaded["groups"] == data["groups"]
    assert loaded["nodes"] == data["nodes"]
    assert loaded["positions"] == data["positions"]


async def test_groups_must_name_nodes_once(engine, folder):
    data = json.loads(code_graph(engine).to_json())
    group = {"name": "a", "nodes": ["node", "gone"]}
    data["groups"] = [group, {"name": "b", "nodes": ["node"]}]
    path = folder.parent / "wrong.json"
    path.write_text(json.dumps(data))
    with pytest.raises(GraphValidationError) as raised:
        load_graph(path, registry=engine.registry)[0].validate()
    assert "has no node 'gone'" in str(raised.value)
    assert "is in two groups" in str(raised.value)


@pytest.mark.parametrize("missing", ["interpreter", "folder"])
async def test_a_program_that_did_not_start_did_nothing(
    engine, folder, scheduler, tmp_path, missing
):
    python, work = tmp_path / "python", tmp_path / "work"
    settings = {"interpreters": {"python": str(python)}, "working_dir": str(work)}
    if missing == "interpreter":
        work.mkdir()
    else:
        python.symlink_to(sys.executable)
    graph = make_graph(engine)
    graph.add_output("out", "any")
    node = graph.add(
        "builtin:python-code",
        name="node",
        inputs={"code": DOUBLE, "number": 21},
        ports=PORTS,
        execution=settings,
    )
    node.outputs.result > graph.outputs.out
    failed = await engine.cook(graph, cook_folder=folder, scheduler=scheduler)
    assert "Cannot start" in failed.errors["node"]
    if missing == "interpreter":
        python.symlink_to(sys.executable)
    else:
        work.mkdir()
    again = await engine.cook(failed.cook_path)
    assert again.outputs == {"out": 42}, again.errors


async def test_code_that_failed_is_uncertain(engine, folder, scheduler):
    graph = code_graph(engine, "raise ValueError('broken')")
    failed = await engine.cook(graph, cook_folder=folder, scheduler=scheduler)
    again = await engine.cook(failed.cook_path)
    assert "may have happened" in again.errors["node"]
