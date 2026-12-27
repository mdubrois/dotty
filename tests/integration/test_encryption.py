"""Nothing readable reaches the disk when a cook has a cipher."""

# system imports
import json
import logging
import sys

# third-party imports
import pytest

# local imports
from dotty import AesGcmCipher, EncryptionError, load_graph
from helpers import (
    CALLS,
    CONTROL,
    LOOKUP,
    MODEL,
    all_text,
    chain,
    events_of,
    make_engine,
    make_graph,
    reply,
)

MARKER = "MIGRAINE"
CIPHER = AesGcmCipher(AesGcmCipher.new_key())


@pytest.fixture(params=["filesystem", "sqlite"])
def engine(request):
    return make_engine(store=request.param)


def assert_unreadable(folder, *texts):
    found = all_text(folder) + "\n".join(str(path) for path in folder.rglob("*"))
    for text in (MARKER, "test:echo", *texts):
        assert text not in found


async def test_everything_is_encrypted(engine, folder, api):
    # A value in a record, a large one in a file, messages, tools, logs and chunks.
    def talk(inputs, context):
        context.log(f"log {MARKER}")
        context.stream("text", f"chunk {MARKER}")

    CONTROL["note"] = talk
    calls = [("1", "lookup", json.dumps({"city": MARKER}))]
    api.post("/chat/completions").mock(side_effect=[reply(calls=calls), reply(MARKER)])
    graph = make_graph(engine)
    graph.add_input("text", str)
    graph.add_output("answer", str)
    graph.add_output("large", str)
    note = graph.add("test:echo", name="note")
    large = graph.add(
        "test:echo", name="large", inputs={"text": MARKER + "x" * 1_100_000}
    )
    agent = graph.add(
        "builtin:agent-loop", name="agent", inputs={"model": MODEL, "tools": [LOOKUP]}
    )
    graph.connect(graph.inputs.text, note.inputs.text)
    graph.connect(note.outputs.text, agent.inputs.prompt)
    graph.connect(agent.outputs.text, graph.outputs.answer)
    graph.connect(large.outputs.text, graph.outputs.large)
    run = await engine.start(
        graph, inputs={"text": MARKER}, cook_folder=folder, cipher=CIPHER
    )
    result = await run.result()
    assert result.status == "cooked", result.errors
    assert result.outputs["answer"] == MARKER
    assert MARKER in "".join(event.model_dump_json() for event in await events_of(run))
    data = result.cook_path.with_suffix("")
    assert list((data / "values").iterdir())
    assert_unreadable(folder, run.status("note").node_uid)

    # Resuming with an equal key finds everything in the cache.
    CALLS.clear()
    again = await engine.cook(result.cook_path, cipher=CIPHER)
    assert again.outputs == result.outputs and CALLS == []


async def test_without_a_cipher_the_same_search_finds_it(engine, folder):
    await engine.cook(chain(engine, "a", text=MARKER), cook_folder=folder)
    with pytest.raises(AssertionError):
        assert_unreadable(folder)


async def test_failures_are_encrypted_and_not_logged(engine, folder, caplog):
    def fail(inputs, context):
        raise ValueError(f"cannot read {inputs.text}")

    CONTROL["a"] = fail
    with caplog.at_level(logging.DEBUG):
        result = await engine.cook(
            chain(engine, "a", "b", text=MARKER), cook_folder=folder, cipher=CIPHER
        )
    assert MARKER in result.errors["a"]
    assert "Node failed: a" in caplog.text and MARKER not in caplog.text
    assert_unreadable(folder)


async def test_file_names_do_not_allow_guesses(engine, folder, api):
    api.post("/chat/completions").mock(return_value=reply("yes"))
    graph = make_graph(engine)
    graph.add("builtin:inference", name="a", inputs={"model": MODEL, "prompt": MARKER})
    run = await engine.start(graph, cook_folder=folder, cipher=CIPHER)
    await run.result()
    record = await run.record(run.status("a").cook_id)
    names = [path.stem for path in folder.rglob("*")]
    digests = record.outputs["messages"]["items"]
    assert len(digests) == 2 and not set(digests) & set(names)
    assert record.cook_key not in all_text(folder) + "".join(names)


async def test_the_cipher_is_needed_to_resume(engine, folder):
    graph = chain(engine, "a", text=MARKER)
    path = (await engine.cook(graph, cook_folder=folder, cipher=CIPHER)).cook_path
    before = path.read_bytes()
    with pytest.raises(EncryptionError, match="Give the cipher"):
        await engine.cook(path)
    with pytest.raises(EncryptionError, match="Give the cipher"):
        load_graph(path, registry=engine.registry)
    with pytest.raises(EncryptionError, match="not the one"):
        await engine.cook(path, cipher=AesGcmCipher(AesGcmCipher.new_key()))
    assert path.read_bytes() == before


async def test_a_readable_cook_does_not_become_encrypted(engine, folder):
    graph = chain(engine, "a")
    path = (await engine.cook(graph, cook_folder=folder)).cook_path
    with pytest.raises(EncryptionError, match="without a cipher"):
        await engine.cook(path, cipher=CIPHER)
    with pytest.raises(EncryptionError, match="without a cipher"):
        await engine.cook(engine.prepare(graph, cook_folder=folder), cipher=CIPHER)


async def test_prepared_cooks_keep_their_cipher(engine, folder):
    graph = chain(engine, "a", text=MARKER)
    cook_graph = engine.prepare(graph, cook_folder=folder, cipher=CIPHER)
    assert (await engine.cook(cook_graph)).outputs == {"out": MARKER}
    assert_unreadable(folder)


async def test_a_design_file_is_read_as_usual(engine, folder, tmp_path):
    design = tmp_path / "design.json"
    design.write_text(chain(engine, "a", text="public").to_json())
    result = await engine.cook(design, cook_folder=folder, cipher=CIPHER)
    assert result.outputs == {"out": "public"}
    assert "public" not in all_text(folder)


async def test_data_never_goes_to_another_program(engine, folder, tmp_path):
    graph = chain(engine, "a", text=MARKER)
    with pytest.raises(EncryptionError, match="out-of-process"):
        await engine.cook(
            graph, cook_folder=folder, cipher=CIPHER, scheduler="out-of-process"
        )
    assert not folder.exists(), "refused before anything is written"
    started = tmp_path / "started"
    program = tmp_path / "python"
    program.write_text(f'#!/bin/sh\ntouch {started}\nexec {sys.executable} "$@"\n')
    program.chmod(0o755)
    graph = make_graph(engine, execution={"interpreters": {"python": str(program)}})
    graph.add("test:echo", name="a", inputs={"text": MARKER})
    result = await engine.cook(graph, cook_folder=folder, cipher=CIPHER)
    assert "in-process scheduler" in result.errors["a"]
    assert not started.exists()
    assert_unreadable(folder)
