"""The same behavior is expected of every artifact store."""

# system imports
import multiprocessing
import time
from datetime import datetime
from pathlib import Path

# third-party imports
import pytest

# local imports
from dotty import AesGcmCipher, CookLockedError, EncryptionError, NotFoundError
from dotty.adapters.outbound.cook_repository import FileCookRepository
from dotty.adapters.outbound.value_store import ParquetValueStore
from dotty.application.value_codec import decode, encode
from dotty.domain.events import CookRecord, NodeLog, NodeStarted, RunRecord, Timing
from dotty.domain.identity import new_uid
from dotty.postgres import PostgresStore
from helpers import hold_lock

CIPHER = AesGcmCipher(bytes(32))


LEASE = 1.5
"""Seconds before Postgres forgets a dead owner."""


@pytest.fixture(params=["filesystem", "sqlite", "postgres", "pooler"])
def make_repository(request):
    """Return a function that makes a repository, as another process would."""

    def make(limit=100):
        if request.param in ("filesystem", "sqlite"):
            sqlite = request.param == "sqlite"
            return FileCookRepository(sqlite=sqlite, inline_limit=limit)
        dsn, schema = request.getfixturevalue(f"{request.param}_database")
        store = PostgresStore(dsn, schema=schema, lease_seconds=LEASE)
        return store.repository(limit)

    make()
    return make


@pytest.fixture(params=["plain", "encrypted"])
def opened(request, make_repository, tmp_path):
    """Return a repository, a cook graph and its data, locked as during a run."""
    repository = make_repository()
    if request.param == "encrypted":
        repository = repository.with_cipher(CIPHER)
    ref = repository.create(
        {"uid": new_uid(), "a": 1}, name="g", time=datetime(2026, 1, 2), folder=tmp_path
    )
    store = repository.open_data(ref).artifacts
    store.lock()
    yield repository, ref, store
    store.unlock()


def record(cook_id="c1", status="cooked"):
    return CookRecord(
        cook_id=cook_id,
        cook_key="k",
        run_id="r",
        node_uid="u",
        node_path="a/b",
        type="test:echo",
        type_version="0.1.0",
        status=status,
        outputs={"text": "é"},
        timing=Timing(
            queued_at="q", started_at="s", finished_at="f", wait_ms=1, cook_ms=2
        ),
    )


def test_records_and_cache(opened, make_repository):
    repository, path, store = opened
    assert store.find_cached("k") is store.read_record("c1") is None
    store.write_record(record())
    store.write_record(record("c0", "failed"))
    assert store.find_cached("k") == record(), "a failure is not a result"
    store.write_record(record("c2"))
    other = make_repository(limit=1)
    if repository.encrypted:
        with pytest.raises(EncryptionError, match="Give the cipher"):
            other.open_data(path).artifacts.read_record("c1")
        other = other.with_cipher(CIPHER)
    again = other.open_data(path)
    assert again.artifacts.find_cached("k") == record("c2")
    assert type(again.artifacts) is type(store)


def test_started_marks(opened):
    store = opened[2]
    assert not store.has_started("k")
    store.mark_started("k", "c1")
    store.mark_started("k", "c2")
    assert store.has_started("k") and not store.has_started("other")
    store.write_record(record(status="failed"))
    assert store.has_started("k"), "the action may have happened"
    store.write_record(record(), clear_started=True)
    store.write_record(record(), clear_started=True)
    assert not store.has_started("k")


def test_insertions_and_logs(opened):
    store = opened[2]
    assert store.read_insertion("k") is None and store.read_log("c") == []
    store.write_insertion("k", {"port": "a"})
    store.write_record(record("c"), [{"message": "x\u2028\ny"}, {"message": "z"}])
    assert store.read_insertion("k") == {"port": "a"}
    assert store.read_log("c") == [{"message": "x\u2028\ny"}, {"message": "z"}]


def event(cls, seq, **more):
    return cls(run_id="r", seq=seq, time="t", node_uid="u", node_path="a", **more)


def test_events_are_read_with_a_cursor(opened):
    store = opened[2]
    assert store.read_events("r", 0) == ([], 0)
    first = event(NodeStarted, 1)
    second = event(NodeLog, 2, level="info", message="line\nbreak \u2028")
    store.append_events("r", [first])
    events, cursor = store.read_events("r", 0)
    assert events == [first]
    store.append_events("r", [second])
    assert store.read_events("r", cursor)[0] == [second]
    assert store.read_events("r", 0)[0] == [first, second]


def test_runs(opened):
    store = opened[2]
    for run_id, started in (("b", "2"), ("a", "1"), ("c", "3")):
        store.write_run(
            RunRecord(run_id=run_id, cook_uid="u", status="cooked", started_at=started)
        )
    assert [run.run_id for run in store.read_runs()] == ["a", "b", "c"]
    assert store.read_run("a") == store.read_runs()[0]
    assert store.read_run("nope") is store.read_run("../runs/a") is None


def test_the_graph_is_replaced(opened):
    repository, ref, store = opened
    assert repository.read(ref).graph["a"] == 1
    store.write_graph({"a": 2})
    store.write_graph({"a": "é"})
    assert repository.read(ref).graph == {"a": "é"}


def test_the_lock_is_released_when_its_owner_dies(opened):
    repository, path, store = opened
    store.unlock()
    context = multiprocessing.get_context("spawn")
    ready, release = context.Event(), context.Event()
    database = getattr(repository, "_database", None)
    where = (database.dsn, database.schema, LEASE) if database else None
    process = context.Process(target=hold_lock, args=(path, ready, release, where))
    process.start()
    assert ready.wait(30)
    with pytest.raises(CookLockedError):
        store.lock()
    process.kill()
    process.join()
    deadline = time.monotonic() + 20
    while where:
        try:
            store.lock()
            break
        except CookLockedError:
            assert time.monotonic() < deadline
            time.sleep(0.1)
    else:
        store.lock()
    with pytest.raises(CookLockedError):
        repository.open_data(path).artifacts.lock()
    store.unlock()


MESSAGE = {
    "role": "user",
    "content": "hi",
    "tool_calls": [],
    "tool_call_id": None,
    "reasoning_details": None,
    "source_path": None,
    "category": None,
    "tokens": None,
    "context_tokens": None,
}


def test_messages(opened):
    repository, path, store = opened
    store.unlock()
    data = repository.open_data(path)
    data.artifacts.lock()
    values = data.values
    values.put_message("d1", MESSAGE)
    values.put_message("d1", MESSAGE)
    assert values.get_message("d1") == MESSAGE
    with pytest.raises(NotFoundError, match="missing"):
        values.get_message("d2")
    data.artifacts.write_record(record())
    data.artifacts.unlock()
    again = repository.open_data(path).values
    assert again.get_messages(["d1", "d1"]) == [MESSAGE, MESSAGE]
    if not isinstance(path, Path):
        return
    # Older databases have their messages in files.
    ParquetValueStore.put_message(values, "d2", MESSAGE)
    assert values.get_message("d2") == MESSAGE


LOOKS_LIKE_A_REFERENCE = {
    "$ref": "/etc/passwd",
    "digest": "../../x",
    "type": "any",
    "count": 1,
}


@pytest.mark.parametrize(
    ("kind", "value", "inline"),
    [
        ("str", "short", True),
        ("str", "x" * 200, False),
        ("str", "\ud800" + "x" * 200, False),
        ("list[str]", ["x" * 60, "y" * 60], False),
        ("list[int]", list(range(100)), False),
        ("list[int]", [2**70] * 20, False),
        ("list[any]", [1, "a", None, {"b": [1]}] * 20, False),
        ("dict[str, any]", {"a": "x" * 200}, False),
        ("vector", [0.5, 0.25], False),
        ("list[vector]", [[0.5, 0.25], [1.0, 2.0]], False),
        ("list[vector]", [[0.5], [1.0, 2.0]], False),
        ("list[vector]", [], True),
        ("message", MESSAGE, False),
        ("list[message]", [MESSAGE, MESSAGE], False),
        ("list[any]", [MESSAGE], False),
        ("list[list[message]]", [[MESSAGE], []], True),
        ("any", LOOKS_LIKE_A_REFERENCE, False),
        ("any", {"$ref": "#/defs/a"}, True),
        ("any", None, True),
    ],
)
def test_values_are_the_same_after_storage(opened, kind, value, inline):
    repository, ref, store = opened
    store.unlock()
    data = repository.open_data(ref)
    data.artifacts.lock()
    nested = kind.startswith("list[list")
    data.values.inline_limit = 999 if nested else 100
    stored = encode(data.values, kind, value)
    assert (stored == value or nested) is inline
    assert decode(data.values, kind, stored) == value
    data.artifacts.write_record(record())
    data.artifacts.unlock()
    assert decode(repository.open_data(ref).values, kind, stored) == value
