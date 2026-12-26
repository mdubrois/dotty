"""Nodes that take a part of a list, and read or write files and web addresses."""

# system imports
import json
import logging

# third-party imports
import httpx
import pytest
import respx

# local imports
from dotty import AesGcmCipher
from helpers import FakeEnvironment, all_text, events_of, make_engine, make_graph

FILE_KEY = "MDEyMzQ1Njc4OTAxMjM0NTY3ODkwMTIzNDU2Nzg5MDE="
KEY = "${ENV_VAR.FILE_KEY}"
URL = "https://example.test/items"


@pytest.fixture(params=["in-process", "out-of-process"])
def scheduler(request):
    return request.param


@pytest.fixture
def engine():
    variables = {"FILE_KEY": FILE_KEY, "API_TOKEN": "tok3n"}
    return make_engine(environment=FakeEnvironment(**variables))


@pytest.fixture
def web():
    with respx.mock(assert_all_called=False) as router:
        yield router


def one(engine, type, output, **inputs):
    """Return a graph of one node, whose output is the output of the graph."""
    graph = make_graph(engine)
    graph.add_output("out", "any")
    node = graph.add(f"builtin:{type}", name="node", inputs=inputs)
    graph.connect(node.outputs[output], graph.outputs.out)
    return graph


async def cook(engine, folder, type, output, scheduler=None, cipher=None, **inputs):
    graph = one(engine, type, output, **inputs)
    return await engine.cook(
        graph, cook_folder=folder, scheduler=scheduler, cipher=cipher
    )


@pytest.mark.parametrize(
    ("index", "expected"),
    [
        ("0", "a"),
        ("-1", "d"),
        ("[2]", "c"),
        (":1", ["a"]),
        ("[:1]", ["a"]),
        ("1:3", ["b", "c"]),
        ("[-2:]", ["c", "d"]),
        ("::2", ["a", "c"]),
        ("[ : : -1 ]", ["d", "c", "b", "a"]),
        ("9:", []),
    ],
)
async def test_list_element(engine, folder, index, expected):
    items = ["a", "b", "c", "d"]
    result = await cook(
        engine, folder, "list-element", "element", items=items, index=index
    )
    assert result.outputs == {"out": expected}, result.errors


@pytest.mark.parametrize(
    ("index", "problem"),
    [
        ("4", "the list has 4"),
        ("", "is not an index"),
        ("[]", "is not an index"),
        ("len(items)", "is not an index"),
        ("1:2:3:4", "is not an index"),
        ("::0", "cannot be 0"),
    ],
)
async def test_list_element_refuses(engine, folder, index, problem):
    result = await cook(
        engine, folder, "list-element", "element", items=[1, 2, 3, 4], index=index
    )
    assert problem in result.errors["node"]


async def test_text_file(engine, folder, tmp_path, scheduler):
    path = tmp_path / "new" / "note.txt"
    saved = await cook(
        engine, folder, "save-file", "path", scheduler, content="été", file=str(path)
    )
    assert saved.outputs == {"out": str(path.resolve())}, saved.errors
    assert path.read_text(encoding="utf-8") == "été"
    read = await cook(engine, folder, "read-file", "content", scheduler, file=str(path))
    assert read.outputs == {"out": "été"}, read.errors


async def test_json_file(engine, folder, tmp_path):
    path, value = tmp_path / "data.json", {"é": [1, None, {"a": True}]}
    inputs = {"file": str(path), "as_json": True}
    await cook(engine, folder, "save-file", "path", content=value, **inputs)
    text = path.read_text(encoding="utf-8")
    assert text == json.dumps(value, indent=4, ensure_ascii=False) + "\n"
    read = await cook(engine, folder, "read-file", "content", **inputs)
    assert read.outputs == {"out": value}


async def test_encrypted_file(engine, folder, tmp_path, scheduler):
    path = tmp_path / "secret.json"
    inputs = {"file": str(path), "as_json": True, "key": KEY}
    saved = await cook(
        engine,
        folder,
        "save-file",
        "path",
        scheduler,
        content=["private"],
        encrypt=True,
        **inputs,
    )
    assert saved.status == "cooked", saved.errors
    assert b"private" not in path.read_bytes()
    moved = path.rename(tmp_path / "moved.json")
    inputs["file"] = str(moved)
    read = await cook(
        engine, folder, "read-file", "content", scheduler, decrypt=True, **inputs
    )
    assert read.outputs == {"out": ["private"]}, read.errors
    assert FILE_KEY not in all_text(folder)

    plain = await cook(engine, folder, "read-file", "content", file=str(moved))
    assert "Turn on decrypt" in plain.errors["node"]
    other = make_engine(environment=FakeEnvironment(FILE_KEY="A" * 43 + "="))
    wrong = await cook(other, folder, "read-file", "content", decrypt=True, **inputs)
    assert "The key is wrong" in wrong.errors["node"]


async def test_file_problems(engine, folder, tmp_path):
    path = tmp_path / "plain.txt"
    path.write_text("{not json")
    binary = tmp_path / "image.png"
    binary.write_bytes(b"\x89PNG\xff")
    short = make_engine(environment=FakeEnvironment(FILE_KEY="c2hvcnQ="))
    for user, type, inputs, problem in [
        (engine, "read-file", {"file": str(tmp_path / "no")}, "No such file"),
        (engine, "read-file", {"file": str(tmp_path)}, "Cannot read"),
        (engine, "read-file", {"file": str(binary)}, "not a text file"),
        (engine, "read-file", {"file": str(path), "as_json": True}, "is not JSON"),
        (engine, "read-file", {"file": str(path), "decrypt": True}, "Set the key"),
        (
            engine,
            "read-file",
            {"file": str(path), "decrypt": True, "key": KEY},
            "was not encrypted",
        ),
        (engine, "save-file", {"file": str(path), "content": [1]}, "Write as JSON"),
        (
            short,
            "save-file",
            {"file": str(path), "content": "x", "encrypt": True, "key": KEY},
            "must be 32 bytes",
        ),
    ]:
        output = "content" if type == "read-file" else "path"
        result = await cook(user, folder, type, output, **inputs)
        assert problem in result.errors["node"]
        assert "c2hvcnQ=" not in result.errors["node"]
    assert path.read_text() == "{not json"


async def test_a_file_is_read_again_in_each_run(engine, folder, tmp_path):
    path = tmp_path / "note.txt"
    path.write_text("one")
    first = await cook(engine, folder, "read-file", "content", file=str(path))
    path.write_text("two")
    again = await engine.cook(first.cook_path)
    assert (first.outputs["out"], again.outputs["out"]) == ("one", "two")


async def test_an_encrypted_cook_saves_nothing_readable(engine, folder, tmp_path):
    cipher = AesGcmCipher(AesGcmCipher.new_key())
    path = tmp_path / "out.txt"
    inputs = {"content": "private", "file": str(path)}
    result = await cook(engine, folder, "save-file", "path", cipher=cipher, **inputs)
    assert "Turn on encrypt" in result.errors["node"] and not path.exists()
    result = await cook(
        engine,
        folder,
        "save-file",
        "path",
        cipher=cipher,
        encrypt=True,
        key=KEY,
        **inputs,
    )
    assert result.status == "cooked" and b"private" not in path.read_bytes()


async def test_get(engine, folder, web, scheduler, caplog):
    caplog.set_level(logging.DEBUG)
    route = web.get(URL).respond(json={"items": [1]})
    graph = one(
        engine,
        "http-get",
        "data",
        url=f"{URL}?q=private",
        headers={"X-Kind": "test"},
        **{"token": "${ENV_VAR.API_TOKEN}"},
    )
    run = await engine.start(graph, cook_folder=folder, scheduler=scheduler)
    result = await run.result()
    assert result.outputs == {"out": {"items": [1]}}, result.errors
    headers = route.calls.last.request.headers
    assert headers["authorization"] == "Bearer tok3n" and headers["x-kind"] == "test"
    assert "tok3n" not in all_text(folder) + str(await events_of(run)) + caplog.text
    assert "private" not in "".join(
        r.getMessage() for r in caplog.records if r.name.startswith("http")
    )
    await engine.cook(result.cook_path)
    assert route.call_count == 2


async def test_get_text_and_errors(engine, folder, web):
    web.get(URL).respond(text="hello")
    result = await cook(engine, folder, "http-get", "text", url=URL)
    assert result.outputs == {"out": "hello"}
    web.get(URL).respond(404, text="nothing here")
    result = await cook(engine, folder, "http-get", "text", url=f"{URL}?q=private")
    assert "answered 404" in result.errors["node"]
    assert "nothing here" in result.errors["node"]
    assert "private" not in result.errors["node"]
    web.get(URL).respond(200, text="{", headers={"content-type": "application/json"})
    result = await cook(engine, folder, "http-get", "text", url=URL)
    assert "is not JSON" in result.errors["node"]
    for url in ("file:///etc/passwd", "example.test", "http://"):
        result = await cook(engine, folder, "http-get", "text", url=url)
        assert "must start with http" in result.errors["node"]


@pytest.mark.parametrize(
    ("body", "content", "kind"),
    [
        ({"a": "é"}, '{"a": "é"}', "application/json"),
        ("plain", "plain", "text/plain; charset=utf-8"),
        (None, "", None),
    ],
)
async def test_post_body(engine, folder, web, scheduler, body, content, kind):
    route = web.post(URL).respond(201, json={"id": 7})
    result = await cook(
        engine, folder, "http-post", "data", scheduler, url=URL, body=body
    )
    assert result.outputs == {"out": {"id": 7}}, result.errors
    request = route.calls.last.request
    assert request.content.decode() == content
    assert request.headers.get("content-type") == kind


async def test_post_keeps_the_content_type_given(engine, folder, web):
    route = web.post(URL).respond(200)
    headers = {"content-type": "application/xml"}
    await cook(
        engine, folder, "http-post", "status", url=URL, body="<a/>", headers=headers
    )
    assert route.calls.last.request.headers.get_list("content-type") == [
        "application/xml"
    ]


async def test_post_is_never_repeated_by_itself(engine, folder, web):
    route = web.post(URL).respond(200, text="done")
    result = await cook(engine, folder, "http-post", "text", url=URL)
    await engine.cook(result.cook_path)
    assert route.call_count == 1


@pytest.mark.parametrize(
    ("answer", "uncertain"),
    [
        ({"return_value": httpx.Response(500)}, True),
        ({"return_value": httpx.Response(302, headers={"location": "/x"})}, True),
        ({"side_effect": httpx.ReadTimeout("slow")}, True),
        ({"return_value": httpx.Response(422)}, False),
        ({"side_effect": httpx.ConnectError("refused")}, False),
    ],
)
async def test_a_failed_post(engine, folder, web, answer, uncertain):
    route = web.post(URL).mock(**answer)
    failed = await cook(engine, folder, "http-post", "text", url=URL)
    assert failed.status == "failed" and route.call_count == 1
    route.side_effect = None
    route.mock(return_value=httpx.Response(200, text="done"))
    again = await engine.cook(failed.cook_path)
    assert (again.status == "failed") is uncertain
    if uncertain:
        assert "may have happened" in again.errors["node"]
        assert route.call_count == 1
        again = await engine.cook(failed.cook_path, recook=["node"])
    assert again.outputs == {"out": "done"} and route.call_count == 2


async def test_a_file_is_written_in_every_run(engine, folder, tmp_path):
    path = tmp_path / "note.txt"
    graph = make_graph(engine)
    graph.add_input("text", str)
    node = graph.add("builtin:save-file", name="node", inputs={"file": str(path)})
    graph.inputs.text > node.inputs.content
    cook_graph = engine.prepare(graph, inputs={"text": "a"}, cook_folder=folder)
    for text in ("a", "b", "a"):
        result = await engine.cook(cook_graph, inputs={"text": text})
        assert result.status == "cooked", result.errors
        assert path.read_text() == text
    path.unlink()
    await engine.cook(cook_graph)
    assert path.read_text() == "a"


@pytest.mark.parametrize("mode", [0o600, 0o755])
async def test_a_replaced_file_keeps_its_mode(engine, folder, tmp_path, mode):
    path = tmp_path / "note.txt"
    path.write_text("old")
    path.chmod(mode)
    await cook(engine, folder, "save-file", "path", content="new", file=str(path))
    assert path.read_text() == "new"
    assert path.stat().st_mode & 0o777 == mode


@pytest.mark.parametrize(
    "wrong",
    [
        {"headers": {"X-Kind": "é☃"}},
        {"headers": {"X-Kind": "a\nb"}},
        {"headers": {"X Kind": "a"}},
    ],
)
async def test_a_post_that_cannot_be_sent(engine, folder, web, wrong):
    route = web.post(URL).respond(200, text="done")
    failed = await cook(engine, folder, "http-post", "text", url=URL, **wrong)
    assert failed.status == "failed" and not route.called
    again = await engine.cook(failed.cook_path)
    assert "may have happened" not in again.errors["node"]


async def test_a_token_with_a_line_break(folder, web):
    engine = make_engine(environment=FakeEnvironment(API_TOKEN="tok3n\n"))  # noqa: S106
    route = web.get(URL).respond(401, text="tok3n is wrong")
    token = {"token": "${ENV_VAR.API_TOKEN}"}
    run = await engine.start(
        one(engine, "http-get", "text", url=URL, **token), cook_folder=folder
    )
    await run.result()
    assert route.calls.last.request.headers["authorization"] == "Bearer tok3n"
    assert "tok3n" not in all_text(folder) + str(await events_of(run))


async def test_a_token_that_no_header_can_hold(folder, web):
    engine = make_engine(
        environment=FakeEnvironment(API_TOKEN="tok3n\nmore")  # noqa: S106
    )
    token = {"token": "${ENV_VAR.API_TOKEN}"}
    run = await engine.start(
        one(engine, "http-get", "text", url=URL, **token), cook_folder=folder
    )
    result = await run.result()
    assert "token" in result.errors["node"]
    assert "tok3n" not in all_text(folder) + str(await events_of(run))
