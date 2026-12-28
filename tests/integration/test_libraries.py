# system imports
import json
import shutil
import sys
from pathlib import Path

# third-party imports
import pytest

# local imports
from dotty import ConformError, load_graph
from dotty.bootstrap import make_registry
from dotty.domain.errors import LibraryError
from helpers import make_engine

LIBRARY = Path(__file__).parents[1] / "fixtures" / "my_library"


@pytest.fixture
def copy(tmp_path):
    path = tmp_path / "my_library"
    shutil.copytree(LIBRARY, path)
    return path


def stored(tmp_path, version, **inputs):
    data = {
        "name": "g",
        "description": "d",
        "version": "0.1.0",
        "inputs": {"mark": {"type": "str"}},
        "outputs": {"out": {"type": "str"}},
        "nodes": [
            {
                "name": "a",
                "type": "my_library:shout",
                "type_version": version,
                "inputs": {"text": "hi", **inputs},
            }
        ],
        "edges": [
            {"source": "graph.inputs.mark", "target": "a.inputs.mark"},
            {"source": "a.outputs.text", "target": "graph.outputs.out"},
        ],
    }
    path = tmp_path / "old.json"
    path.write_text(json.dumps(data))
    return path


async def test_old_nodes_are_conformed(tmp_path, folder):
    engine = make_engine([LIBRARY])
    path = stored(tmp_path, "0.1.0")
    before = path.read_bytes()
    graph, report = load_graph(path, registry=engine.registry)
    [change] = report.changes
    assert (change.node_path, change.to_version) == ("a", "0.2.0")
    assert graph.spec.edges[0].target == "a.inputs.suffix"
    assert path.read_bytes() == before
    result = await engine.cook(path, inputs={"mark": "?"}, cook_folder=folder)
    assert result.outputs == {"out": "HI?"}


@pytest.mark.parametrize(
    ("version", "problem"), [("0.0.1", "lacks a conform step"), ("9.0.0", "is newer")]
)
def test_versions_that_cannot_be_reached(tmp_path, version, problem):
    engine = make_engine([LIBRARY])
    with pytest.raises(ConformError, match=f"a: .*{version}.*{problem}"):
        load_graph(stored(tmp_path, version), registry=engine.registry)


def test_several_versions_side_by_side(copy, tmp_path):
    source = (copy / "nodes" / "shout.py").read_text()
    old = source.split("@Shout.conform_step")[0]
    old = old.replace('"0.2.0"', '"0.1.0"').replace("suffix", "mark")
    (copy / "nodes" / "shout_old.py").write_text(old)
    data = json.loads((copy / "library.json").read_text())
    data["python_modules"].append("nodes/shout_old.py")
    (copy / "library.json").write_text(json.dumps(data))
    registry = make_registry([copy])
    path = stored(tmp_path, "0.1.0")
    graph, report = load_graph(path, registry=registry)
    assert graph.spec.nodes[0].type_version == "0.1.0" and not report.changes
    graph, report = load_graph(path, registry=registry, conform="latest")
    assert graph.spec.nodes[0].type_version == "0.2.0" and report.changes


def test_library_problems(copy, tmp_path):
    before = list(sys.path)
    make_registry([copy])
    assert sys.path == before
    with pytest.raises(LibraryError, match="namespace 'my_library'"):
        make_registry([copy, LIBRARY])
    with pytest.raises(LibraryError, match="missing"):
        make_registry([tmp_path / "nope"])
    file = copy / "library.json"
    data = json.loads(file.read_text())

    def write(**changes):
        file.write_text(json.dumps({**data, **changes}))

    write(namespace="builtin")
    with pytest.raises(LibraryError, match="'builtin'"):
        make_registry([copy])
    (tmp_path / "outside.py").write_text("raise SystemExit")
    write(python_modules=["../outside.py"])
    with pytest.raises(LibraryError, match="inside"):
        make_registry([copy])
    shutil.copy(copy / "nodes" / "shout.py", copy / "nodes" / "again.py")
    write(python_modules=["nodes/shout.py", "nodes/again.py"])
    with pytest.raises(LibraryError, match="declared twice"):
        make_registry([copy])
