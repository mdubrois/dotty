"""Cook graphs that live in Postgres only, on machines that share nothing else."""

# system imports
import asyncio
import json
import logging
import multiprocessing
import tempfile
import uuid
from pathlib import Path

# third-party imports
import pytest

# local imports
from dotty import (
    AesGcmCipher,
    CookChangedError,
    CookLockedError,
    EncryptionError,
    InferenceReply,
    LeaseLostError,
    NotFoundError,
    StoreError,
    TokenUsage,
    ToolCall,
    Vector,
)
from dotty.adapters.outbound.postgres.database import Database
from dotty.domain.errors import DottyError
from dotty.postgres import PostgresStore, schema_sql
from helpers import (
    CALLS,
    CONTROL,
    KEY,
    LOOKUP,
    MODEL,
    FakeModel,
    chain,
    cook_until_killed,
    events_of,
    make_engine,
    make_graph,
)

psycopg = pytest.importorskip("psycopg")
LEASE = 1.5
MARKER = "MIGRAINE"
CIPHER = AesGcmCipher(bytes(range(32)))


@pytest.fixture(params=["postgres", "pooler"])
def database(request):
    return request.getfixturevalue(f"{request.param}_database")


@pytest.fixture
def machine(database):
    """Return a function that makes an engine sharing nothing with the others."""

    def make(**more):
        dsn, schema = database
        store = PostgresStore(dsn, schema=schema, lease_seconds=LEASE)
        return make_engine(store=store, **more)

    return make


@pytest.fixture
def sql(database):
    """Return a function that executes SQL, with ``@`` before each table."""
    dsn, schema = database
    with psycopg.connect(dsn, autocommit=True, prepare_threshold=None) as connection:

        def execute(query, *values):
            cursor = connection.execute(query.replace("@", f'"{schema}".'), values)
            return cursor.fetchall() if cursor.description else []

        yield execute


@pytest.fixture
def tables(sql, database):
    names = sql(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = %s",
        database[1],
    )
    return {name for (name,) in names} - {"schema_version"}


@pytest.fixture(autouse=True)
def no_files(tmp_path, monkeypatch):
    """Check that nothing stays on the disk."""
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    monkeypatch.chdir(tmp_path)
    yield
    assert [path for path in tmp_path.rglob("*") if path != scratch] == []


async def reach(engine, source, node="a", **options):
    """Start a run and wait until it is stuck in a node."""
    reached = asyncio.Event()

    async def stop(inputs, context):
        reached.set()
        await asyncio.Event().wait()

    CONTROL[node] = stop
    run = await engine.start(source, **options)
    async with asyncio.timeout(20):
        await reached.wait()
    del CONTROL[node]
    return run


async def after_lease(engine, uid, **options):
    """Cook as soon as the lease of a dead process expired."""
    async with asyncio.timeout(30):
        while True:
            try:
                return await engine.cook(uid, **options)
            except CookLockedError:
                await asyncio.sleep(0.1)


@pytest.mark.parametrize("cipher", [None, CIPHER], ids=["plain", "encrypted"])
async def test_another_machine_resumes(machine, cipher):
    options = {"cipher": cipher, "owner": "me"}
    first = await machine().cook(chain(machine(), "a", "b"), **options)
    assert first.cook_path is None and uuid.UUID(first.cook_uid)
    assert CALLS == ["a", "b"]
    CALLS.clear()
    assert (await machine().cook(first.cook_uid, **options)).outputs == first.outputs
    assert CALLS == []
    engine = machine()
    cook_graph = engine.open(first.cook_uid, **options)
    added = cook_graph.graph.add("test:echo", name="c")
    cook_graph.graph.connect(cook_graph.graph.node("b").outputs.text, added.inputs.text)
    run = await engine.start(cook_graph)
    assert (await run.result()).status == "cooked"
    assert CALLS == ["c"] and run.status("a").from_cache
    events = await events_of(run)
    assert [event.seq for event in events] == list(range(1, len(events) + 1))
    assert len(machine().open(first.cook_uid, **options).spec.body.nodes) == 3


@pytest.mark.parametrize("kind", ["test:echo", "test:unsafe"])
async def test_a_killed_process(machine, database, kind):
    engine = machine()
    uid = engine.prepare(chain(engine, "a", "b", type=kind)).uid
    context = multiprocessing.get_context("spawn")
    ready = context.Event()
    process = context.Process(
        target=cook_until_killed, args=((*database, LEASE), uid, ready)
    )
    process.start()
    assert await asyncio.to_thread(ready.wait, 60)
    process.kill()
    process.join()
    with pytest.raises(CookLockedError):
        await engine.cook(uid)
    result = await after_lease(machine(), uid)
    if kind == "test:echo":
        assert result.outputs == {"out": "hello"} and CALLS == ["b"]
    else:
        assert CALLS == [] and "may have happened" in result.errors["b"]


async def test_only_one_of_two_engines_gets_a_cook(machine):
    uid = machine().prepare(chain(machine(), "a")).uid
    waiting = asyncio.Event()

    async def wait(inputs, context):
        await waiting.wait()

    CONTROL["a"] = wait
    starts = [machine().start(uid) for _ in range(4)]
    found = await asyncio.gather(*starts, return_exceptions=True)
    waiting.set()
    runs = [item for item in found if not isinstance(item, Exception)]
    others = [item for item in found if isinstance(item, Exception)]
    assert len(runs) == 1 and {type(item) for item in others} == {CookLockedError}
    assert (await runs[0].result()).status == "cooked" and CALLS == ["a"]


async def test_a_long_node_keeps_its_lease(machine):
    run = await reach(machine(), chain(machine(), "a"))
    await asyncio.sleep(LEASE * 1.5)
    with pytest.raises(CookLockedError):
        await machine().cook(run.cook_graph.uid)
    await run.cancel()
    assert (await machine().cook(run.cook_graph.uid)).status == "cooked"


async def test_a_run_whose_lease_was_taken_writes_nothing(machine, sql, tables):
    run = await reach(machine(), chain(machine(), "a", "b"))
    uid, store = run.cook_graph.uid, run.cook_graph.data.artifacts
    sql(
        "UPDATE @cooks SET lease_token = gen_random_uuid(), "
        "lease_expires_at = now() + interval '1 hour' WHERE id = %s",
        uid,
    )

    def rows():
        return {
            name: sql(f"SELECT * FROM @{name} WHERE cook = %s", uid) for name in kept
        }

    kept = tables - {"cooks"}
    before = rows()
    with pytest.raises(LeaseLostError):
        store.mark_started("k", "c")
    with pytest.raises(LeaseLostError):
        store.write_graph({"a": 1})
    async with asyncio.timeout(20):
        with pytest.raises(LeaseLostError, match="stopped"):
            await run.result()
    assert rows() == before
    assert sql("SELECT lease_token IS NOT NULL FROM @cooks WHERE id = %s", uid) == [
        (True,)
    ], "the lease of the other run stays"
    sql("UPDATE @cooks SET lease_expires_at = now() WHERE id = %s", uid)
    assert (await machine().cook(uid)).status == "cooked"


async def test_deleting_a_cook_stops_its_run(machine):
    engine = machine()
    run = await reach(engine, chain(engine, "a"))
    machine().delete_cook(run.cook_graph.uid)
    async with asyncio.timeout(20):
        with pytest.raises(LeaseLostError):
            await run.result()


async def test_a_graph_changed_elsewhere_is_not_overwritten(machine):
    engine = machine()
    uid = (await engine.cook(chain(engine, "a"))).cook_uid
    old, new = engine.open(uid), machine().open(uid)
    for cook_graph, name in ((new, "new"), (old, "old")):
        cook_graph.graph.add("test:echo", name=name, inputs={"text": name})
    await machine().cook(new)
    with pytest.raises(CookChangedError, match="Open it again"):
        await engine.cook(old)
    names = [node.name for node in engine.open(uid).spec.body.nodes]
    assert names == ["a", "new"]
    assert (await machine().cook(new)).status == "cooked", "it can go on"


USAGE = TokenUsage(input_tokens=1, output_tokens=1)


def agent(engine):
    graph = make_graph(engine, name=f"graph_{MARKER}")
    graph.add_output("answer", str)
    node = graph.add(
        "builtin:agent-loop",
        name=f"agent_{MARKER.lower()}",
        inputs={"model": MODEL, "tools": [LOOKUP], "prompt": MARKER},
    )
    graph.connect(node.outputs.text, graph.outputs.answer)
    bad = graph.add("test:echo", name=f"bad_{MARKER.lower()}", inputs={"text": MARKER})
    large = MARKER + "x" * 1_100_000
    graph.add("test:echo", name="large", inputs={"text": large})
    return graph, bad.name


async def test_nothing_is_readable_with_a_cipher(machine, sql, tables, caplog):
    def fail(inputs, context):
        context.log(f"log {MARKER}")
        context.stream("text", MARKER)
        raise ValueError(f"cannot read {MARKER}")

    async def cook(cipher):
        call = ToolCall(id="1", name="lookup", arguments=json.dumps({"city": MARKER}))
        model = FakeModel(
            InferenceReply(text="", tool_calls=(call,), usage=USAGE),
            InferenceReply(text=MARKER, usage=USAGE),
        )
        engine = machine(inference={"openrouter": model})
        graph, bad = agent(engine)
        CONTROL[bad] = fail
        run = await engine.start(graph, cipher=cipher, owner="me")
        result = await run.result()
        assert result.outputs == {"answer": MARKER} and list(result.errors) == [bad]
        record = run.status()
        known = [MARKER, "test:echo", "lookup", record.started_at[:10], KEY]
        known += [status.node_uid for status in record.nodes.values()]
        known += [status.node_path for status in record.nodes.values()]
        text = []
        for name in tables:
            key = "id" if name == "cooks" else "cook"
            rows = sql(f"SELECT * FROM @{name} WHERE {key} = %s", result.cook_uid)
            assert rows or name in ("started", "insertions"), name
            for row in rows:
                shown = [
                    (
                        item.decode("utf-8", "replace")
                        if isinstance(item, bytes)
                        else str(item)
                    )
                    for item in (row[:3] + row[5:] if name == "cooks" else row)
                ]
                text += shown
        found = "\n".join(text).lower()
        return {item for item in known if item.lower() in found}

    with caplog.at_level(logging.DEBUG):
        assert await cook(CIPHER) == set()
    assert MARKER not in caplog.text
    assert MARKER in await cook(None), "the search works"


async def test_wrong_keys_and_moved_rows_are_refused(machine, sql):
    engine = machine()
    graph = chain(engine, "a", text=MARKER)
    one, two = [await engine.cook(graph, cipher=CIPHER) for _ in range(2)]
    with pytest.raises(EncryptionError, match="Give the cipher"):
        engine.open(one.cook_uid)
    with pytest.raises(EncryptionError, match="not the one"):
        engine.open(one.cook_uid, cipher=AesGcmCipher(AesGcmCipher.new_key()))
    # The same content has unrelated names in two cook graphs.
    keys = [
        sql("SELECT cook_key FROM @cache WHERE cook = %s", item.cook_uid)
        for item in (one, two)
    ]
    assert keys[0] != keys[1]
    for table in ("records", "runs", "events"):
        sql(
            f"UPDATE @{table} new SET data = old.data FROM @{table} old "
            "WHERE new.cook = %s AND old.cook = %s",
            two.cook_uid,
            one.cook_uid,
        )
    store = engine.open(two.cook_uid, cipher=CIPHER).data.artifacts
    [[cook_id]] = sql("SELECT cook_id FROM @records WHERE cook = %s", two.cook_uid)
    for read in (
        lambda: store.read_record(cook_id),
        store.read_runs,
        lambda: store.read_events(two.run_id, 0),
    ):
        with pytest.raises(EncryptionError, match="not the one"):
            read()
    # Even with the ids of the row, which are not secret.
    sql("DELETE FROM @records WHERE cook = %s", two.cook_uid)
    sql(
        "INSERT INTO @records SELECT %s, cook_id, data FROM @records WHERE cook = %s",
        two.cook_uid,
        one.cook_uid,
    )
    [[cook_id]] = sql("SELECT cook_id FROM @records WHERE cook = %s", two.cook_uid)
    with pytest.raises(EncryptionError, match="not the one"):
        store.read_record(cook_id)
    sql(
        "UPDATE @cooks SET graph = (SELECT graph FROM @cooks WHERE id = %s) "
        "WHERE id = %s",
        one.cook_uid,
        two.cook_uid,
    )
    with pytest.raises(EncryptionError, match="not the one"):
        engine.open(two.cook_uid, cipher=CIPHER)


async def test_owners(machine, sql, tables):
    engine = machine()
    graph = chain(engine, "a")
    me = str(uuid.uuid4())
    mine = (await engine.cook(graph, owner=me)).cook_uid
    free = (await engine.cook(graph)).cook_uid
    errors = []

    async def refused(uid, owner):
        for use in (engine.open, engine.delete_cook):
            with pytest.raises(NotFoundError) as error:
                use(uid, owner=owner)
            errors.append(str(error.value))
        with pytest.raises(NotFoundError) as error:
            await engine.cook(uid, owner=owner)
        errors.append(str(error.value))

    await refused(mine, "other")
    await refused(mine, None)
    with pytest.raises(NotFoundError):
        engine.open(free, owner=me)
    opened = engine.open(mine, owner=me)
    with pytest.raises(NotFoundError):
        await engine.cook(opened, owner="other")
    engine.delete_cook(mine, owner=me)
    await refused(mine, me)
    assert len(set(errors)) == 1, "nothing tells that it exists"
    more = [(await engine.cook(graph, owner=me)).cook_uid for _ in range(2)]
    assert engine.delete_cooks(owner=me) == 2 and engine.delete_cooks(owner=me) == 0
    for name in tables:
        key = "id" if name == "cooks" else "cook"
        query = f"SELECT {key} FROM @{name} WHERE {key} = ANY(%s::uuid[])"
        assert sql(query, [mine, *more]) == []
    assert engine.open(free).uid == free


async def test_large_values_and_vectors(machine, sql):
    engine = machine()
    graph = make_graph(engine)
    graph.add_input("vector", Vector)
    graph.add_output("vector", Vector)
    graph.inputs.vector > graph.outputs.vector
    graph.add_output("large", str)
    node = graph.add("test:echo", name="a", inputs={"text": "x" * 1_500_000})
    graph.connect(node.outputs.text, graph.outputs.large)
    inputs = {"vector": [0.5, 0.25]}
    result = await engine.cook(graph, inputs=inputs, cipher=CIPHER)
    assert result.status == "cooked", result.errors
    query = "SELECT count(*) FROM @large_values WHERE cook = %s"
    assert sql(query, result.cook_uid) == [(2,)]
    CALLS.clear()
    again = await machine().cook(result.cook_uid, cipher=CIPHER)
    assert again.outputs == result.outputs and CALLS == []
    assert len(again.outputs["large"]) == 1_500_000


async def test_connections_that_died_are_replaced(machine, sql, database, request):
    run = await reach(machine(), chain(machine(), "a", "b"))
    killed = sql(
        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
        "WHERE pid <> pg_backend_pid() AND datname = current_database() "
        "AND backend_type = 'client backend' AND query LIKE %s",
        f"%{database[1]}%",
    )
    # Behind a pooler, the only connection can be the one that asks.
    assert killed or "pooler" in request.node.name
    run.cook_graph.data.artifacts.write_insertion("k", {"a": 1})
    assert run.cook_graph.data.artifacts.read_insertion("k") == {"a": 1}
    await run.cancel()
    assert (await machine().cook(run.cook_graph.uid)).status == "cooked"


async def test_connections_close_with_the_run(machine, monkeypatch):
    opened = []
    connect = psycopg.connect

    def spy(*args, **kwargs):
        opened.append(connect(*args, **kwargs))
        return opened[-1]

    monkeypatch.setattr(psycopg, "connect", spy)
    engine = machine()
    await engine.cook(chain(engine, "a"))
    assert opened and all(connection.closed for connection in opened)


async def test_the_tables_are_checked(database, sql, caplog):
    dsn, schema = database
    engine = make_engine(store=PostgresStore(dsn, schema="dotty_nowhere"))
    with pytest.raises(StoreError, match=r"are missing.*schema_sql\('dotty_nowhere'"):
        engine.prepare(chain(engine, "a"))
    sql("UPDATE @schema_version SET version = 0")
    try:
        engine = make_engine(store=PostgresStore(dsn, schema=schema))
        with pytest.raises(StoreError, match="version 1 is needed"):
            engine.prepare(chain(engine, "a"))
    finally:
        sql("UPDATE @schema_version SET version = 1")
    for wrong in ('a"; DROP TABLE x; --', "", "a.b", "é", "1a", "a" * 64):
        with pytest.raises(DottyError, match="cannot be the name"):
            schema_sql(wrong)
        with pytest.raises(DottyError, match="cannot be the name"):
            PostgresStore(dsn, schema=wrong)


async def test_errors_never_show_the_connection_string(caplog, tmp_path):
    secret = "hunter2secret"
    for dsn in (
        f"postgresql://user_{secret}:{secret}@127.0.0.1:1/{secret}",
        f"postgresql://{secret}:%%%@host",
    ):
        with caplog.at_level(logging.DEBUG), pytest.raises(StoreError) as error:
            engine = make_engine(store=PostgresStore(dsn))
            engine.prepare(chain(engine, "a"))
        shown, problem = [], error.value
        while problem is not None:
            shown.append(repr(problem))
            problem = problem.__context__ or problem.__cause__
        assert secret not in "".join(shown) + caplog.text


def loop_graph(engine, turns):
    graph = make_graph(engine)
    previous = None
    for number in range(turns):
        inputs = {"model": MODEL, "prompt": f"question {number}", "tools": [LOOKUP]}
        node = graph.add("builtin:agent-loop", name=f"turn_{number}", inputs=inputs)
        if previous:
            graph.connect(previous.outputs.messages, node.inputs.messages)
        previous = node
    return graph


async def test_a_new_turn_needs_few_queries(machine, monkeypatch):
    sent = []
    execute = Database.execute
    monkeypatch.setattr(
        Database, "execute", lambda *args: (sent.append(args[2]), execute(*args))[1]
    )

    async def turn(uid, number, tools):
        calls = [
            ToolCall(id=str(i), name="lookup", arguments=json.dumps({"city": f"c{i}"}))
            for i in range(tools)
        ]
        replies = [
            InferenceReply(text="", tool_calls=(call,), usage=USAGE) for call in calls
        ]
        model = FakeModel(*replies, InferenceReply(text="done", usage=USAGE))
        engine = machine(inference={"openrouter": model})
        graph = loop_graph(engine, number)
        source = graph
        if uid:
            source = engine.open(uid)
            source.replace_design(graph)
        sent.clear()
        result = await engine.cook(source)
        assert result.status == "cooked", result.errors
        assert not model.replies
        return result.cook_uid, len(sent), len(model.requests[-1].messages)

    uid, _, messages = await turn(None, 1, 3)
    assert messages == 7
    # Resuming costs the same whatever the length of the discussion.
    uid, second, messages = await turn(uid, 2, 0)
    assert messages == 9
    uid, _, _ = await turn(uid, 3, 5)
    uid, fourth, messages = await turn(uid, 4, 0)
    assert messages == 23
    # One more for each half second that the events take.
    assert max(second, fourth) <= 14


async def test_design_files_are_still_read(machine, tmp_path):
    engine = machine()
    path = tmp_path / "design.json"
    path.write_text(chain(engine, "a").to_json())
    try:
        assert (await engine.cook(path)).outputs == {"out": "hello"}
        path.write_text(json.dumps({**json.loads(path.read_text()), "cook": {"a": 1}}))
        with pytest.raises(DottyError, match="cook file"):
            engine.open(Path(path))
    finally:
        path.unlink()


def test_a_neon_connection_string_is_used_as_it_is():
    dsn = (
        "postgresql://me:secret@ep-a-pooler.eu-central-1.aws.neon.tech/neondb"
        "?sslmode=require&channel_binding=require"
    )
    settings = Database(dsn, "dotty")._settings
    assert settings["sslmode"] == settings["channel_binding"] == "require"
    assert settings["host"].startswith("ep-a-pooler")


async def test_a_role_that_only_reads_and_writes_rows(postgres_database):
    dsn, schema = postgres_database
    role = f"app_{uuid.uuid4().hex}"
    with psycopg.connect(dsn, autocommit=True) as connection:
        connection.execute(f"CREATE ROLE {role} LOGIN PASSWORD 'app'")
        connection.execute(f'GRANT USAGE ON SCHEMA "{schema}" TO {role}')
        connection.execute(
            "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES "
            f'IN SCHEMA "{schema}" TO {role}'
        )
        try:
            limited = psycopg.conninfo.make_conninfo(dsn, user=role, password="app")
            engine = make_engine(store=PostgresStore(limited, schema=schema))
            result = await engine.cook(chain(engine, "a", type="test:unsafe"))
            assert result.status == "cooked"
            engine.delete_cook(result.cook_uid)
        finally:
            connection.execute(f"DROP OWNED BY {role}")
            connection.execute(f"DROP ROLE {role}")
