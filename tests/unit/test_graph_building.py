# system imports
import json

# third-party imports
import pytest

# local imports
from dotty import (
    EdgeError,
    Graph,
    GraphValidationError,
    NotFoundError,
    SerializationError,
    load_graph,
    save_graph,
)
from helpers import chain, limit_seven, make_graph


def test_connect_rejects_bad_edges(engine):
    graph = make_graph(engine)
    a = graph.add("test:echo", name="a", inputs={"text": "x"})
    b = graph.add("test:echo", name="b")
    infer = graph.add("builtin:inference", name="i", inputs={"model": "m"})
    edge = a.outputs.text > b.inputs.text
    with pytest.raises(TypeError, match="one connection per line"):
        bool(edge)
    with pytest.raises(EdgeError, match="one edge"):
        a.outputs.text > b.inputs.text
    with pytest.raises(EdgeError, match="cycle"):
        b.outputs.text > a.inputs.text
    with pytest.raises(EdgeError, match="cannot be connected"):
        a.outputs.text > infer.inputs.messages
    with pytest.raises(EdgeError, match="secret"):
        a.outputs.text > infer.inputs.api_key
    with pytest.raises(EdgeError, match="start from an output"):
        a.inputs.text > infer.inputs.prompt
    with pytest.raises(AttributeError, match="has no port"):
        _ = a.outputs.nothing


def test_edges_never_skip_a_level(engine):
    parent = make_graph(engine)
    outside = parent.add("test:echo", name="outside", inputs={"text": "x"})
    child = chain(engine, "inside")
    parent.add(child, name="child")
    with pytest.raises(EdgeError, match="same graph"):
        outside.outputs.text > child.node("inside").inputs.text


def test_multiple_ports_keep_the_order(engine):
    graph = make_graph(engine)
    merge = graph.add("builtin:merge-texts", name="merge")
    for name in ("b", "a"):
        node = graph.add("test:echo", name=name, inputs={"text": name})
        graph.connect(node.outputs.text, merge.inputs.texts)
    assert [edge.source for edge in graph.spec.edges] == [
        "b.outputs.text",
        "a.outputs.text",
    ]


def test_add_rejects_bad_nodes(engine):
    graph = make_graph(engine)
    graph.add("test:echo", name="a")
    for name in ("a", "graph", "camelCase", "1a", "a-b"):
        with pytest.raises(GraphValidationError):
            graph.add("test:echo", name=name)
    with pytest.raises(NotFoundError, match="DOTTY_LIBRARY_PATH"):
        graph.add("nope:echo", name="b")
    with pytest.raises(GraphValidationError, match="no input 'x'"):
        graph.add("test:echo", name="b", inputs={"x": 1})
    with pytest.raises(GraphValidationError, match="secret"):
        graph.add("test:leaky", name="b", inputs={"secret": "sk-1"})
    with pytest.raises(GraphValidationError, match="secret port"):
        graph.add("test:echo", name="b", inputs={"text": "${ENV_VAR.A_KEY}"})


def test_hooks_must_be_importable(engine):
    graph = make_graph(engine)
    node = graph.add("test:echo", name="a", pre_cook=[limit_seven])
    assert node.spec.hooks.pre_cook == ("helpers:limit_seven",)
    with pytest.raises(SerializationError):
        graph.add("test:echo", name="b", pre_cook=[lambda context: None])


def test_loading_reports_every_problem(engine):
    body = {
        "inputs": {},
        "outputs": {"x": {"type": "str"}},
        "nodes": [{"name": "deep", "type": "test:echo"}],
        "edges": [],
    }
    data = {
        "name": "g",
        "description": "d",
        "version": "1.0",
        "nodes": [
            {"name": "a", "type": "nope:x", "type_version": "0.1.0"},
            {"name": "b", "type": "test:echo", "inputs": {"text": 3}},
            {"name": "c", "type": "builtin:graph", "body": body},
        ],
        "edges": [{"source": "a.outputs.x", "target": "c.deep.inputs.text"}],
    }
    with pytest.raises(GraphValidationError) as caught:
        Graph.from_json(json.dumps(data), engine.registry)
    text = str(caught.value)
    for part in ("semver", "a: Unknown", "b: input", "c/deep: input", "edge"):
        assert part in text
    with pytest.raises(GraphValidationError, match="b: extra"):
        data["nodes"] = [{"name": "b", "type": "test:echo", "extra": 1}]
        Graph.from_json(json.dumps(data), engine.registry)


def test_cycles_in_files_are_rejected(engine):
    data = {
        "name": "g",
        "description": "d",
        "version": "1.0.0",
        "nodes": [{"name": n, "type": "test:echo"} for n in "ab"],
        "edges": [
            {"source": "a.outputs.text", "target": "b.inputs.text"},
            {"source": "b.outputs.text", "target": "a.inputs.text"},
        ],
    }
    with pytest.raises(GraphValidationError, match="cycle"):
        Graph.from_json(json.dumps(data), engine.registry)


def test_files_round_trip(engine, tmp_path):
    graph = make_graph(engine)
    graph.add(chain(engine, "a", "b"), name="child")
    path = tmp_path / "graph.json"
    save_graph(graph, path)
    loaded, report = load_graph(path, registry=engine.registry)
    assert loaded.to_json() == path.read_text()
    assert report.changes == ()
    with pytest.raises(NotFoundError):
        load_graph(tmp_path / "missing.json", registry=engine.registry)
