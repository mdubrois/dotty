# system imports
import json
import re
import subprocess
import sys
from pathlib import Path

# third-party imports
import pytest

# local imports
from dotty import Graph, load_graph
from helpers import make_engine, reply, sent

ROOT = Path(__file__).parents[2]


@pytest.mark.parametrize("path", sorted((ROOT / "examples/graphs").glob("*.json")))
def test_example_graphs_are_canonical(path):
    graph, report = load_graph(path)
    assert json.loads(graph.to_json()) == json.loads(path.read_text())
    assert not report.changes and isinstance(graph, Graph)


def run_python(arguments, folder):
    return subprocess.run(  # noqa: S603
        [sys.executable, *arguments],
        cwd=folder,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    ).stdout


def test_example_script(tmp_path):
    output = run_python([str(ROOT / "examples/shout.py")], tmp_path)
    assert output == "['HELLO!', 'WORLD!']\n"


def test_readme_code(tmp_path):
    text = (ROOT / "README.md").read_text()
    code = re.search(r"```python\n(.*?)```", text, re.S).group(1)
    assert run_python(["-c", code], tmp_path) == "Hello Ada\n"


NO_MODEL = [
    ("hello", {"name": "Ada"}, {"text": "Hello Ada"}),
    ("branches", {"text": "Is it?"}, {"text": "IS IT?"}),
    ("branches", {"text": "It Is."}, {"text": "it is."}),
    (
        "for-each",
        {"words": ["a", "bc"]},
        {"report": "1. a: 1 letters\n2. bc: 2 letters"},
    ),
    ("nested", {"name": " ada  lovelace "}, {"text": "Hello Ada Lovelace"}),
]


@pytest.mark.parametrize(("name", "inputs", "outputs"), NO_MODEL)
async def test_examples_without_a_model(name, inputs, outputs, folder):
    path = ROOT / f"examples/graphs/{name}.json"
    result = await make_engine().cook(path, inputs=inputs, cook_folder=folder)
    assert (result.status, result.outputs) == ("cooked", outputs)


async def test_compare_example(api, folder):
    api.post("/chat/completions").mock(
        side_effect=lambda request: reply(
            "both" if b"Compare" in request.content else "one"
        )
    )
    result = await make_engine().cook(
        ROOT / "examples/graphs/compare.json",
        inputs={"topics": ["tides", "waves"]},
        cook_folder=folder,
    )
    assert result.outputs == {"comparison": "both"}


async def test_tools_example(api, folder, monkeypatch):
    monkeypatch.chdir(ROOT)
    call = ("c1", "get_weather", '{"city": "Oslo"}')
    route = api.post("/chat/completions").mock(
        side_effect=[reply(calls=[call]), reply("Cold.")]
    )
    result = await make_engine().cook(
        ROOT / "examples/graphs/tools.json",
        inputs={"question": "And Oslo?"},
        cook_folder=folder,
    )
    assert result.outputs == {"answer": "Cold.", "steps": 2}
    assert sent(route)["messages"][-1]["content"] == "Oslo: snow, -3 °C"


async def test_discussion_example(api, folder):
    route = api.post("/chat/completions").mock(
        side_effect=[reply("Paris."), reply("The Seine.")]
    )
    result = await make_engine().cook(
        ROOT / "examples/graphs/discussion.json",
        inputs={"question": "Capital?", "follow_up": "River?"},
        cook_folder=folder,
    )
    assert result.outputs == {"answer": "The Seine."}
    contents = [message["content"] for message in sent(route)["messages"]]
    assert contents == ["Capital?", "Paris.", "River?"]


def test_agent_guide_code(tmp_path):
    text = (ROOT / "docs/agent.md").read_text()
    (tmp_path / "examples").symlink_to(ROOT / "examples")
    blocks = re.findall(r"```python\n(.*?)```", text, re.S)
    alone = [block for block in blocks if "PostgresStore" not in block]
    output = "".join(run_python(["-c", block], tmp_path) for block in alone)
    for expected in (
        "input operand",
        "['Hello Ada', 'Hello Alan']",
        "{'text': 'Goodbye Ada'}",
        "{'text': 'Goodbye Alan'}",
        "whisper cooked None",
    ):
        assert expected in output


def test_agent_guide_code_for_postgres(tmp_path, postgres_database, monkeypatch):
    dsn, schema = postgres_database
    monkeypatch.setenv("DATABASE_URL", dsn)
    monkeypatch.setenv("COOK_KEY", "ab" * 32)
    (tmp_path / "examples").symlink_to(ROOT / "examples")
    text = (ROOT / "docs/agent.md").read_text()
    [block] = re.findall(r"```python\n([^`]*?PostgresStore.*?)```", text, re.S)
    output = run_python(["-c", block.replace('"dotty")', f'"{schema}")')], tmp_path)
    assert output.startswith("cooked ") and "0 others" in output


def test_agent_guide_json():
    text = (ROOT / "docs/agent.md").read_text()
    [block] = re.findall(r"```json\n(.*?)```", text, re.S)
    shown = Graph.from_json(block).spec
    real = load_graph(ROOT / "examples/graphs/hello.json")[0].spec
    assert shown.edges == real.edges
    assert [(n.name, n.type, n.inputs) for n in shown.nodes] == [
        (n.name, n.type, n.inputs) for n in real.nodes
    ]


def test_every_example_is_in_the_human_guide():
    text = (ROOT / "docs/human.md").read_text()
    for path in (ROOT / "examples/graphs").glob("*.json"):
        assert f"### {path.stem}\n" in text
        assert f"](images/{path.stem}.png)" in text
        assert (ROOT / f"docs/images/{path.stem}.png").is_file()


@pytest.mark.parametrize("name", ["README.md", "docs/human.md", "docs/agent.md"])
def test_guide_links(name):
    page = ROOT / name
    for link in re.findall(r"\]\(([^)]+)\)", page.read_text()):
        if link.startswith("http"):
            continue
        file, _, anchor = link.partition("#")
        target = page.parent / file if file else page
        assert target.exists(), link
        if anchor:
            titles = re.findall(r"^#+ (.+)$", target.read_text(), re.M)
            slugs = [
                re.sub(r"[^\w\- ]", "", t).lower().replace(" ", "-") for t in titles
            ]
            assert anchor in slugs, link
