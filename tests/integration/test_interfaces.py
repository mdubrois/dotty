# system imports
import asyncio
import json
import re
import signal
import subprocess
import sys
from importlib import metadata
from pathlib import Path

# third-party imports
import httpx
import pytest

# local imports
from dotty import save_graph
from dotty.adapters.inbound.cli import main
from dotty.adapters.inbound.http import create_app
from helpers import (
    CONTROL,
    MODEL,
    FakeEnvironment,
    chain,
    make_engine,
    make_graph,
    reply,
)

LIBRARY = Path(__file__).parents[1] / "fixtures" / "my_library"


@pytest.fixture
def design(engine, tmp_path):
    graph = make_graph(engine)
    graph.add_input("text", str)
    graph.add_input("count", int, default=1)
    graph.add_output("text", str)
    graph.add_output("count", int)
    node = graph.add("builtin:merge-texts", name="merge")
    graph.inputs.text > node.inputs.texts
    node.outputs.text > graph.outputs.text
    graph.inputs.count > graph.outputs.count
    path = tmp_path / "graphs" / "design.json"
    path.parent.mkdir()
    save_graph(graph, path)
    return path


def test_cli(design, folder, capsys):
    arguments = ["cook", str(design), "--cook-folder", str(folder)]
    more = ["--input", "text=a=b", "--input", "count=3"]
    assert main([*arguments, *more]) == 0
    output = capsys.readouterr()
    assert json.loads(output.out) == {"text": "a=b", "count": 3}
    [cook_file] = folder.glob("*.json")
    assert str(cook_file) in output.err
    assert main(["cook", str(cook_file), "--json"]) == 0
    lines = capsys.readouterr().out.splitlines()
    events = [json.loads(line) for line in lines]
    assert events[-1]["outputs"] == {"text": "a=b", "count": 3}
    assert events[-1]["type"] == "run_finished"


@pytest.mark.parametrize(
    "arguments",
    [
        [],
        ["--input", "text=a", "--input", "count=many"],
        ["--input", "nope=a"],
        ["--input", "text=a", "--scheduler", "distributed"],
        ["--input", "text=a", "--target", "nope"],
        ["--input", "text=a", "--max-parallel", "0"],
    ],
)
def test_cli_invalid_arguments(design, folder, capsys, arguments):
    command = ["cook", str(design), "--cook-folder", str(folder)]
    assert main([*command, *arguments]) == 2
    output = capsys.readouterr()
    assert output.err and not output.out and not folder.exists()


def test_cli_missing_and_broken_files(tmp_path, capsys):
    assert main(["cook", str(tmp_path / "no.json")]) == 2
    (tmp_path / "bad.json").write_text("{")
    assert main(["cook", str(tmp_path / "bad.json")]) == 2


def test_cli_ctrl_c(tmp_path, monkeypatch):
    engine = make_engine([LIBRARY], FakeEnvironment())
    graph = make_graph(engine)
    graph.add("my_library:probe", name="wait", inputs={"action": "wait"})
    path = tmp_path / "wait.json"
    save_graph(graph, path)
    monkeypatch.setenv("DOTTY_LIBRARY_PATH", str(LIBRARY))
    monkeypatch.setenv("PROBE_TOKEN", "x")
    process = subprocess.Popen(  # noqa: S603
        [
            sys.executable,
            "-m",
            "dotty.adapters.inbound.cli",
            "cook",
            str(path),
            "--cook-folder",
            str(tmp_path / "cooks"),
        ],
        stderr=subprocess.PIPE,
        text=True,
    )
    for line in process.stderr:
        if line.startswith("cooking wait"):
            break
    process.send_signal(signal.SIGINT)
    assert process.wait(30) == 130
    process.stderr.close()


@pytest.fixture
async def http(design, folder):
    environment = FakeEnvironment(
        DOTTY_COOK_FOLDER=str(folder), DOTTY_GRAPHS_DIR=str(design.parent)
    )
    engine = make_engine(environment=environment)
    app = create_app(engine.service, environment)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost"
    ) as client:
        client.environment = environment
        client.engine = engine
        yield client
    await engine.service.close()


async def test_http_run(http):
    types = (await http.get("/node-types")).json()
    assert "builtin:inference" in [item["type"] for item in types]
    body = {"graph": "design.json", "inputs": {"text": "hi"}}
    answer = await http.post("/runs", json=body)
    assert answer.status_code == 202
    run = f"/runs/{answer.json()['run_id']}"
    events = (await http.get(f"{run}/events")).text
    assert events.startswith("id: 1\nevent: run_started\n")
    last = await http.get(f"{run}/events", headers={"Last-Event-ID": "2"})
    assert last.text.startswith("id: 3\n") and last.text in events
    status = (await http.get(run)).json()
    assert status["status"] == "cooked"
    assert status["outputs"] == {"text": "hi", "count": 1}
    [node] = (await http.get(f"{run}/nodes")).json()
    by_uid = await http.get(f"{run}/nodes/{node['node_uid']}")
    by_path = await http.get(f"{run}/nodes/merge")
    assert by_uid.json() == by_path.json() == node
    record = await http.get(f"{run}/artifacts/{node['cook_id']}")
    assert record.json()["outputs"] == {"text": "hi"}
    assert (await http.get(f"{run}/usage")).json()["spent"]
    graph = (await http.get(f"{run}/graph")).json()
    assert graph["uid"] == answer.json()["cook_uid"]
    again = await http.post("/runs", json={"cook": graph["uid"]})
    assert again.json()["cook_uid"] == graph["uid"]


async def test_http_cooks_one_node_again(http, design):
    graph = make_graph(http.engine)
    chain = [
        graph.add("test:echo", name=name, inputs={"text": "x"} if name == "a" else {})
        for name in "abc"
    ]
    chain[0].outputs.text > chain[1].inputs.text
    chain[1].outputs.text > chain[2].inputs.text
    save_graph(graph, design)

    async def cook(**body):
        run = (await http.post("/runs", json=body)).json()
        text = (await http.get(f"/runs/{run['run_id']}/events")).text
        events = [json.loads(line[6:]) for line in re.findall("data: .*", text)]
        ended = [event for event in events if event["type"] == "node_finished"]
        return run, {event["node_path"]: event["from_cache"] for event in ended}

    first, cooked = await cook(graph="design.json", target="b")
    assert cooked == {"a": False, "b": False}
    _, cooked = await cook(cook=first["cook_uid"], target="b", recook=["b"])
    assert cooked == {"a": True, "b": False}


async def test_http_messages(http, design, api):
    api.post("/chat/completions").mock(return_value=reply("yes"))
    graph = make_graph(http.engine)
    inputs = {"model": MODEL, "prompt": "question"}
    graph.add("builtin:inference", name="ask", inputs=inputs)
    save_graph(graph, design)
    http.environment.values["OPENROUTER_API_KEY"] = "key"
    started = (await http.post("/runs", json={"graph": "design.json"})).json()
    run = f"/runs/{started['run_id']}"
    await http.get(f"{run}/events")
    node = (await http.get(f"{run}/nodes/ask")).json()
    record = (await http.get(f"{run}/artifacts/{node['cook_id']}")).json()
    digests = record["outputs"]["messages"]["items"]
    found = [(await http.get(f"{run}/messages/{key}")).json() for key in digests]
    assert [(item["role"], item["content"]) for item in found] == [
        ("user", "question"),
        ("assistant", "yes"),
    ]
    for wrong in ("0" * 64, "..%2Flock", "nope"):
        assert (await http.get(f"{run}/messages/{wrong}")).status_code == 404


async def test_web_page(http):
    page = await http.get("/")
    assert page.headers["content-type"].startswith("text/html")
    links = re.findall(r'(?:src|href)="(web/[^"]+)"', page.text)
    assert {"web/app.js", "web/style.css", "web/icon.svg"} <= set(links)
    kinds = {".css": "text/css", ".js": "text/javascript", ".svg": "image/svg+xml"}
    seen = set()
    while links:
        name = links.pop()
        if name in seen:
            continue
        seen.add(name)
        file = await http.get(f"/{name}")
        assert file.status_code == 200, name
        assert file.headers["content-type"].startswith(kinds[Path(name).suffix])
        # An old file of the page must not run next to a newer one.
        assert file.headers["cache-control"] == "no-cache"
        links += [f"web/{item}" for item in re.findall(r'from "\./(.+)"', file.text)]
    assert (await http.get("/web/../http.py")).status_code == 404
    assert (await http.get("/web/%2e%2e/http.py")).status_code == 404


async def test_http_version(http):
    answer = await http.get("/version")
    assert answer.json() == {"version": metadata.version("dotty")}


async def test_http_check(http, design):
    types = (await http.get("/node-types")).json()
    assert all(item["latest"] for item in types)
    assert {item["type"] for item in types if item["needs_body"]} == {
        "builtin:for-each",
        "builtin:graph",
    }
    graph = json.loads(design.read_text())

    async def check():
        answer = await http.post("/graphs/check", json={"graph": graph})
        assert answer.status_code == 200
        return answer.json()

    good = await check()
    assert good["graph"] == graph
    assert good["problems"] == good["refused_edges"] == []
    assert good["needed_inputs"] == {"": ["text"]}
    texts = good["ports"]["merge"]["inputs"]["texts"]
    assert (texts["type"], texts["required"], texts["multiple"]) == (
        "list[str]",
        True,
        True,
    )
    assert (texts["label"], good["ports"]["merge"]["outputs"]["text"]["label"]) == (
        "Texts",
        "Text",
    )
    wrong = {"source": "graph.inputs.item", "target": "merge.inputs.texts"}
    graph["nodes"] += [
        {
            "name": "loop",
            "type": "builtin:for-each",
            "body": {
                "inputs": {"item": {"type": "int"}},
                "outputs": {},
                "nodes": [{"name": "merge", "type": "builtin:merge-texts"}],
                "edges": [wrong],
            },
        },
        {"name": "lost", "type": "nope:nope"},
    ]
    before = json.dumps(graph)
    bad = await check()
    assert json.dumps(graph) == before
    assert bad["ports"]["loop"]["inputs"]["items"]["type"] == "list[int]"
    assert "loop/merge" in bad["ports"] and "lost" not in bad["ports"]
    [refused] = bad["refused_edges"]
    assert refused["path"] == "loop" and "int" in refused["problem"]
    assert any(problem.startswith("lost: ") for problem in bad["problems"])
    del graph["name"]
    malformed = await check()
    assert malformed["graph"] is None and malformed["problems"]


async def test_http_locate(http, design, tmp_path):
    async def locate(name, text):
        body = {"name": name, "text": text}
        answer = await http.post("/graphs/locate", json=body)
        assert answer.status_code == 200
        found = answer.json()
        assert (found["path"] is None) == (found["name"] is None)
        return found["path"]

    text = design.read_text()
    assert await locate(design.name, text) == str(design.resolve())
    assert await locate(design.name, f"{text} ") is None
    assert await locate(f"../{design.parent.name}/{design.name}", text) is None
    hidden = design.parent / ".hidden"
    hidden.mkdir()
    (hidden / design.name).write_text(text)
    assert await locate(design.name, text) == str(design.resolve())
    copies = design.parent / "copies"
    copies.mkdir()
    (copies / design.name).write_text(text)
    assert await locate(design.name, text) is None


async def test_http_graph_files(http, design):
    child = {"name": "child", "type": "builtin:graph-file"}
    child["inputs"] = {"file": design.name, "text": "hi"}
    graph = {
        "name": "parent",
        "description": "",
        "version": "0.1.0",
        "outputs": {"text": {"type": "str"}},
        "nodes": [child],
        "edges": [{"source": "child.outputs.text", "target": "graph.outputs.text"}],
    }

    async def check(**more):
        body = {"graph": graph, **more}
        return (await http.post("/graphs/check", json=body)).json()

    refused = await check()
    assert refused["files"] == {} and "cannot be read here" in refused["problems"][0]
    http.environment.values["DOTTY_ALLOW_INLINE_GRAPHS"] = "1"
    good = await check()
    assert good["problems"] == [] and "body" not in good["graph"]["nodes"][0]
    assert good["files"]["child"]["nodes"][0]["name"] == "merge"
    assert set(good["ports"]["child"]["inputs"]) == {"file", "text", "count"}
    itself = await check(graph_path=str(design))
    assert "contain each other" in itself["problems"][0]
    started = await http.post("/runs", json={"graph": graph})
    assert started.status_code == 202, started.text
    run_id = started.json()["run_id"]
    await http.engine.service.get(run_id).result()
    assert (await http.get(f"/runs/{run_id}")).json()["outputs"] == {"text": "hi"}


async def test_http_cancel(http):
    async def wait(inputs, context):
        await asyncio.Event().wait()

    CONTROL["a"] = wait
    http.environment.values["DOTTY_ALLOW_INLINE_GRAPHS"] = "1"
    graph = json.loads(chain(http.engine, "a").to_json())
    answer = (await http.post("/runs", json={"graph": graph})).json()
    locked = await http.post("/runs", json={"cook": answer["cook_uid"]})
    assert locked.status_code == 409
    cancel = await http.post(f"/runs/{answer['run_id']}/cancel")
    assert cancel.json() == {"status": "cancelled"}


async def test_http_refusals(http, tmp_path):
    (tmp_path / "outside.json").write_text("{}")
    for body, status in (
        ({}, 422),
        ({"graph": "../outside"}, 404),
        ({"graph": str(tmp_path / "outside.json")}, 404),
        ({"graph": "nope"}, 404),
        ({"graph": {"name": "x"}}, 403),
        ({"graph": "design"}, 422),
        ({"cook": "x"}, 404),
        ({"graph": "design", "cook_folder": "x"}, 422),
    ):
        answer = await http.post("/runs", json=body)
        assert answer.status_code == status, (body, answer.text)
    assert (await http.get("/runs/nope")).status_code == 404


@pytest.mark.parametrize(
    ("host", "status"),
    [
        ("localhost:8000", 200),
        ("127.0.0.1:8001", 200),
        ("[::1]:8000", 200),
        ("LOCALHOST", 200),
        ("evil.test", 403),
        ("localhost.evil.test", 403),
        ("evil.test:8000", 403),
        ("", 403),
        ("[::1", 403),
    ],
)
async def test_http_refuses_other_hosts(http, host, status):
    answer = await http.get("/node-types", headers={"host": host})
    assert answer.status_code == status
    if status == 403:
        assert "DOTTY_ALLOWED_HOSTS" in answer.json()["detail"]


async def test_http_accepts_the_hosts_of_the_server(http):
    http.environment.values["DOTTY_ALLOWED_HOSTS"] = "my-computer.local, other"
    for host in ("my-computer.local:8000", "other", "localhost"):
        answer = await http.get("/node-types", headers={"host": host})
        assert answer.status_code == 200
    answer = await http.get("/node-types", headers={"host": "evil.test"})
    assert answer.status_code == 403


async def test_http_refuses_requests_of_other_sites(http):
    http.environment.values["DOTTY_ALLOW_INLINE_GRAPHS"] = "1"
    body = {"graph": json.loads(chain(http.engine, "a").to_json())}
    for origin in ("http://evil.test", "null", "http://localhost:9999"):
        answer = await http.post("/runs", json=body, headers={"origin": origin})
        assert answer.status_code == 403, origin
    assert not http.engine.service.runs
    own = {"origin": "http://localhost"}
    assert (await http.post("/runs", json=body, headers=own)).status_code == 202


async def test_http_paths_start_at_the_graph(http, tmp_path):
    http.environment.values["DOTTY_ALLOW_INLINE_GRAPHS"] = "1"
    (tmp_path / "project" / "data").mkdir(parents=True)
    graph = make_graph(http.engine)
    graph.add_output("out", str)
    node = graph.add(
        "builtin:python-code",
        name="node",
        inputs={"code": "import os\noutputs['folder'] = os.getcwd()"},
        ports={"outputs": {"folder": {"type": "str"}}},
        execution={"working_dir": "data"},
    )
    node.outputs.folder > graph.outputs.out
    path = tmp_path / "project" / "g.json"
    body = {"graph": json.loads(graph.to_json()), "graph_path": str(path)}
    started = (await http.post("/runs", json=body)).json()
    result = await http.engine.service.get(started["run_id"]).result()
    assert result.outputs == {"out": str((path.parent / "data").resolve())}


@pytest.mark.parametrize("name", ["~nosuchuser/x.json", "a\0b.json"])
async def test_http_check_of_impossible_paths(http, name):
    http.environment.values["DOTTY_ALLOW_INLINE_GRAPHS"] = "1"
    child = {"name": "child", "type": "builtin:graph-file", "inputs": {"file": name}}
    graph = {"name": "g", "description": "", "version": "0.1.0", "nodes": [child]}
    answer = await http.post("/graphs/check", json={"graph": graph})
    assert answer.status_code == 200
    assert answer.json()["problems"][0].startswith("child: ")
