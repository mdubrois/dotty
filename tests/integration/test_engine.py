"""What an application gives to its engine, and asks from it."""

# system imports
import subprocess
import sys
from importlib import resources

# third-party imports
import pytest

# local imports
from dotty import (
    DottyError,
    Engine,
    GraphValidationError,
    InferenceReply,
    NotFoundError,
    TokenUsage,
)
from helpers import MODEL, TEST_NODES, FakeEnvironment, FakeModel, chain, make_graph


def ask(engine):
    graph = make_graph(engine)
    graph.add_output("answer", str)
    node = graph.add(
        "builtin:inference", name="a", inputs={"model": MODEL, "prompt": "hi"}
    )
    graph.connect(node.outputs.text, graph.outputs.answer)
    return graph


async def test_each_engine_has_its_environment_and_models(folder, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "of the server")
    usage = TokenUsage(input_tokens=1, output_tokens=1)
    for user in ("ann", "bob"):
        model = FakeModel(InferenceReply(text=user, usage=usage))
        engine = Engine(
            environment=FakeEnvironment(OPENROUTER_API_KEY=f"key of {user}"),
            inference={"openrouter": model},
        )
        result = await engine.cook(ask(engine), cook_folder=folder)
        assert result.outputs == {"answer": user}
        assert [request.api_key for request in model.requests] == [f"key of {user}"]


async def test_the_environment_has_the_settings(folder):
    engine = Engine(environment=FakeEnvironment(DOTTY_COOK_FOLDER=str(folder)))
    result = await engine.cook(make_graph(engine))
    assert result.cook_path.parent == folder
    with pytest.raises(DottyError, match="nowhere"):
        Engine(environment=FakeEnvironment(DOTTY_LIBRARY_PATH="/nowhere"))


@pytest.mark.parametrize("store", ["filesystem", "sqlite"])
async def test_cook_files_are_opened_by_path_or_uid(store, folder, tmp_path):
    engine = Engine(
        store=store,
        node_types={"test": TEST_NODES},
        environment=FakeEnvironment(DOTTY_COOK_FOLDER=str(folder)),
    )
    design = chain(engine, "a")
    result = await engine.cook(design)
    for name in (result.cook_uid, result.cook_path, str(result.cook_path)):
        opened = engine.open(name)
        assert opened.uid == result.cook_uid and opened.path == result.cook_path
    with pytest.raises(NotFoundError):
        engine.open("00000000-0000-4000-8000-000000000000")
    path = tmp_path / "design.json"
    path.write_text(design.to_json())
    with pytest.raises(GraphValidationError, match="design graph"):
        engine.open(path)
    # Files have no owner: saying nothing would look like a protection.
    before = sorted(folder.rglob("*"))
    for refused in (
        lambda: engine.prepare(design, owner="me"),
        lambda: engine.open(result.cook_path, owner="me"),
        lambda: engine.delete_cook(result.cook_path),
        lambda: engine.delete_cooks(owner="me"),
    ):
        with pytest.raises(DottyError):
            refused()
    assert sorted(folder.rglob("*")) == before


def test_the_store_says_what_to_install():
    code = (
        "import sys; sys.modules['psycopg'] = None\n"
        "import dotty\n"
        "from dotty.postgres import PostgresStore, schema_sql\n"
        "schema_sql()\n"
        "try: PostgresStore('postgresql://host')\n"
        "except dotty.DottyError as error: print(error)\n"
    )
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert "install dotty[postgres]" in done.stdout


def test_the_types_are_published():
    assert resources.files("dotty").joinpath("py.typed").is_file()
