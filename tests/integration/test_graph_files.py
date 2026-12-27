# system imports
import json

# third-party imports
import pytest

# local imports
from dotty import GraphValidationError, load_graph, save_graph
from helpers import CONTROL, make_graph

FILE = "builtin:graph-file"


def write(path, *, inputs=None, nodes=(), edges=(), outputs=("text",), **more):
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "name": path.stem,
        "description": "",
        "version": "0.1.0",
        "inputs": inputs or {},
        "outputs": {name: {"type": "str"} for name in outputs},
        "nodes": list(nodes),
        "edges": [{"source": start, "target": end} for start, end in edges],
        **more,
    }
    path.write_text(json.dumps(data))
    return path


def step(path, text="${CONTEXT_OPTIONS.word}", **more):
    """Write a graph that puts a word after its input."""
    merge = {"name": "merge", "type": "builtin:merge-texts"}
    merge["inputs"] = {"separator": " "}
    word = {"name": "word", "type": "builtin:text-node", "inputs": {"text": text}}
    return write(
        path,
        inputs={"text": {"type": "str"}},
        nodes=[merge, word],
        edges=[
            ("graph.inputs.text", "merge.inputs.texts"),
            ("word.outputs.text", "merge.inputs.texts"),
            ("merge.outputs.text", "graph.outputs.text"),
        ],
        **more,
    )


def node(name, file, **inputs):
    return {"name": name, "type": FILE, "inputs": {"file": file, **inputs}}


def chained(path, first="one.json", second="parts/two.json"):
    return write(
        path,
        nodes=[node("first", first, text="start"), node("second", second)],
        edges=[
            ("first.outputs.text", "second.inputs.text"),
            ("second.outputs.text", "graph.outputs.text"),
        ],
    )


@pytest.fixture
def design(tmp_path):
    step(tmp_path / "graphs/one.json", context_options={"word": "one"})
    step(tmp_path / "graphs/parts/deep.json", "deep")
    write(
        tmp_path / "graphs/parts/two.json",
        inputs={"text": {"type": "str"}},
        nodes=[node("deep", "deep.json")],
        edges=[
            ("graph.inputs.text", "deep.inputs.text"),
            ("deep.outputs.text", "graph.outputs.text"),
        ],
    )
    return chained(tmp_path / "graphs/main.json")


async def test_graph_files_are_chained(engine, design, folder):
    before = design.read_bytes()
    result = await engine.cook(design, cook_folder=folder)
    assert result.outputs == {"text": "start one deep"}
    assert design.read_bytes() == before
    cooked = json.loads(result.cook_path.read_text())
    first, second = cooked["nodes"]
    assert first["inputs"]["file"] == str(design.parent / "one.json")
    deep = second["body"]["nodes"][0]
    assert deep["inputs"]["file"] == str(design.parent / "parts/deep.json")
    assert deep["body"]["nodes"]


async def test_resuming_does_not_read_the_files_again(engine, design, folder):
    path = (await engine.cook(design, cook_folder=folder)).cook_path
    step(design.parent / "one.json", "changed")
    assert (await engine.cook(path)).outputs == {"text": "start one deep"}
    (design.parent / "one.json").unlink()
    run = await engine.start(path)
    assert (await run.result()).outputs == {"text": "start one deep"}
    assert run.status("first/merge").from_cache
    step(design.parent / "one.json", "changed")
    result = await engine.cook(design, cook_folder=folder)
    assert result.outputs == {"text": "start changed deep"}


async def test_target_inside_a_file(engine, design, folder):
    run = await engine.start(design, cook_folder=folder, target="second/deep/word")
    await run.result()
    assert run.status("second/deep/word").status == "cooked"
    assert run.status("second/deep/merge").status == "idle"


def test_the_design_keeps_only_the_path(engine, design, tmp_path):
    graph, _ = load_graph(design, registry=engine.registry)
    assert [item.spec.body is None for item in graph.nodes] == [False, False]
    copy = design.with_name("copy.json")
    save_graph(graph, copy)
    saved = json.loads(copy.read_text())
    assert [item["inputs"]["file"] for item in saved["nodes"]] == [
        "one.json",
        "parts/two.json",
    ]
    assert not any("body" in item for item in saved["nodes"])


async def test_settings_of_the_file_are_defaults(engine, tmp_path, folder):
    execution = {"env": {"A": "file", "B": "file"}, "working_dir": "here"}
    step(tmp_path / "parts/one.json", "x", execution=execution)
    used = node("one", "parts/one.json", text="t")
    used["execution"] = {"env": {"A": "node"}}
    path = write(
        tmp_path / "main.json",
        nodes=[used],
        edges=[("one.outputs.text", "graph.outputs.text")],
    )
    cook_graph = engine.prepare(path, cook_folder=folder)
    settings = cook_graph.node("one").spec.execution
    assert settings.env == {"A": "node", "B": "file"}
    assert settings.working_dir == str(tmp_path / "parts/here")


async def test_in_python(engine, tmp_path, folder, monkeypatch):
    monkeypatch.chdir(tmp_path)
    step(tmp_path / "one.json", "one")
    step(tmp_path / "two.json", "two")
    graph = make_graph(engine)
    graph.add_output("out", str)
    used = graph.add(FILE, name="used", inputs={"file": "one.json", "text": "a"})
    used.outputs.text > graph.outputs.out
    assert (await engine.cook(graph, cook_folder=folder)).outputs == {"out": "a one"}
    used.set_input("file", "two.json")
    assert (await engine.cook(graph, cook_folder=folder)).outputs == {"out": "a two"}
    cook_graph = engine.prepare(graph, cook_folder=folder)
    with pytest.raises(GraphValidationError, match="cannot be read here"):
        cook_graph.node("used").set_input("file", "one.json")


def problems(engine, path):
    with pytest.raises(GraphValidationError) as error:
        load_graph(path, registry=engine.registry)
    return "\n".join(error.value.errors)


def test_files_that_cannot_be_used(engine, design, tmp_path):
    folder = design.parent
    main = folder / "main.json"
    chained(main, first="nope.json")
    assert "first: there is no graph file" in problems(engine, main)
    chained(main, first="${CONTEXT_OPTIONS.name}")
    assert "must be a path written in the node" in problems(engine, main)
    chained(main, first="main.json")
    assert "main.json > main.json" in problems(engine, main)
    chained(main, first="other.json")
    chained(folder / "other.json", first="main.json")
    assert "main.json > other.json > main.json" in problems(engine, main)
    (folder / "bad.json").write_text("{")
    chained(main, first="bad.json")
    assert "first: in bad.json" in problems(engine, main)
    write(folder / "clash.json", inputs={"file": {"type": "str"}}, outputs=())
    write(main, nodes=[node("clash", "clash.json")], outputs=())
    assert "cannot have an input 'file'" in problems(engine, main)
    write(main, nodes=[{"name": "empty", "type": FILE}], outputs=())
    assert "empty: input 'file' is required" in problems(engine, main)


async def test_cook_files_are_refused(engine, design, folder):
    path = (await engine.cook(design, cook_folder=folder)).cook_path
    main = chained(design.parent / "main.json", first=str(path))
    assert "it is a cook file" in problems(engine, main)


@pytest.mark.parametrize("nested", [False, True])
async def test_generated_nodes_cannot_read_files(engine, design, folder, nested):
    made = {**node("grow_more", str(design)), "type_version": "0.1.0"}
    if nested:
        body = {"nodes": [{**made, "name": "inner"}]}
        made = {"name": "grow_more", "type": "builtin:graph", "body": body}
    CONTROL["patch"] = {"nodes": [made]}
    graph = make_graph(engine)
    graph.add("test:grow", name="grow", inputs={"text": "x"})
    result = await engine.cook(graph, cook_folder=folder)
    assert "cannot read a graph file" in result.errors["grow"]
