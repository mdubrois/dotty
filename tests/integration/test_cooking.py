# system imports
import asyncio
import json
import threading
from types import SimpleNamespace

# third-party imports
import pytest

# local imports
from dotty import (
    CookLockedError,
    GraphLockedError,
    GraphValidationError,
    NotFoundError,
    SchedulerNotAvailableError,
    save_graph,
)
from dotty.adapters.outbound.sqlite_store import SqliteArtifactStore
from dotty.application.cook_session import CookSession
from dotty.domain.identity import child_uid
from dotty.domain.services import PrivacyRules
from helpers import (
    CALLS,
    CONTROL,
    KEY,
    FakeClock,
    all_text,
    broken_hook,
    chain,
    events_of,
    insert_echo,
    limit_seven,
    make_engine,
    make_graph,
    shout_output,
)


async def test_design_graphs_are_never_changed(engine, folder, tmp_path):
    path = tmp_path / "task.json"
    save_graph(chain(engine, "a", "b"), path)
    before = path.read_bytes()
    first = await engine.cook(path, cook_folder=folder)
    second = await engine.cook(path, cook_folder=folder)
    assert path.read_bytes() == before
    assert first.outputs == second.outputs == {"out": "hello"}
    assert CALLS == ["a", "b", "a", "b"]
    assert first.cook_path.name == "task-cook-2026-01-31-14-05-09.json"
    assert second.cook_path.name == "task-cook-2026-01-31-14-05-09-2.json"
    uids = [json.loads(r.cook_path.read_text())["uid"] for r in (first, second)]
    assert uids[0] != uids[1]
    cook = json.loads(first.cook_path.read_text())["cook"]
    assert cook["design_path"] == str(path) and cook["scheduler"] is None


async def test_resuming_a_finished_cook_cooks_nothing(engine, folder):
    first = await engine.cook(chain(engine, "a", "b"), cook_folder=folder)
    CALLS.clear()
    run = await engine.start(first.cook_path)
    result = await run.result()
    assert result.outputs == first.outputs and CALLS == []
    assert run.status("a").from_cache
    assert len(list(folder.glob("*.json"))) == 1


async def test_changing_an_input_dirties_what_follows(engine, folder):
    cook = engine.prepare(chain(engine, "a", "b", "c"), cook_folder=folder)
    await engine.cook(cook)
    CALLS.clear()
    cook.node("a").set_input("text", "other")
    assert (await engine.cook(cook)).outputs == {"out": "other"}
    assert CALLS == ["a", "b", "c"]
    CALLS.clear()
    cook.node("a").set_input("text", "hello")
    assert (await engine.cook(cook)).outputs == {"out": "hello"}
    assert CALLS == []


async def test_recooking(engine, folder):
    cook = engine.prepare(chain(engine, "a", "b", "c"), cook_folder=folder)
    await engine.cook(cook)
    CALLS.clear()
    run = await engine.start(cook, recook=["b"])
    await run.result()
    assert CALLS == ["b"], "an identical output cooks nothing downstream"
    CALLS.clear()
    await engine.cook(cook, recook=["a"], recook_downstream=True)
    assert CALLS == ["a", "b", "c"]
    CALLS.clear()
    CONTROL["a"] = lambda inputs, context: "changed"
    result = await engine.cook(cook, recook=["a"])
    assert CALLS == ["a", "b", "c"] and result.outputs == {"out": "changed"}
    with pytest.raises(NotFoundError):
        await engine.cook(cook, recook=["nope"])


async def test_cache_policy_never(engine, folder):
    graph = make_graph(engine)
    graph.add("test:echo", name="a", inputs={"text": "x"}, cache_policy="never")
    cook = engine.prepare(graph, cook_folder=folder)
    await engine.cook(cook)
    await engine.cook(cook)
    assert CALLS == ["a", "a"]


async def test_target_and_from_node(engine, folder):
    graph = chain(engine, "a", "b", "c")
    graph.add("test:echo", name="alone", inputs={"text": "x"})
    cook = engine.prepare(graph, cook_folder=folder)
    run = await engine.start(cook, target="b")
    await run.result()
    assert CALLS == ["a", "b"]
    assert run.status("c").status == run.status("alone").status == "idle"
    CALLS.clear()
    cook.node("a").set_input("text", "new")
    run = await engine.start(cook, target="a")
    await run.result()
    assert run.status("b").status == "dirty"
    await engine.cook(cook, from_node="b")
    assert CALLS == ["a", "b", "c"]
    with pytest.raises(NotFoundError):
        await engine.cook(graph, target="zzz", cook_folder=folder / "no")
    assert not (folder / "no").exists()


async def test_independent_nodes_overlap(engine, folder):
    graph = make_graph(engine)
    for name in "ab":
        graph.add("test:echo", name=name, inputs={"text": name})
    met = asyncio.Barrier(2)

    async def meet(inputs, context):
        await met.wait()

    CONTROL.update(a=meet, b=meet)
    result = await engine.cook(graph, cook_folder=folder, max_parallel=2)
    assert result.status == "cooked"


async def test_max_parallel(engine, folder):
    graph = make_graph(engine)
    now, most = 0, 0
    met = asyncio.Barrier(2)

    async def count(inputs, context):
        nonlocal now, most
        now += 1
        most = max(most, now)
        async with asyncio.timeout(5):
            await met.wait()
        for _ in range(20):
            await asyncio.sleep(0)
        now -= 1

    for index in range(6):
        graph.add("test:echo", name=f"n{index}", inputs={"text": "x"})
        CONTROL[f"n{index}"] = count
    await engine.cook(graph, cook_folder=folder, max_parallel=2)
    assert most == 2


async def test_nested_graphs_cook_with_one_slot(engine, folder):
    inner = make_graph(engine, "inner")
    inner.add_input("text", str)
    inner.add_output("text", str)
    echo = inner.add("test:echo", name="echo")
    inner.inputs.text > echo.inputs.text
    echo.outputs.text > inner.outputs.text
    middle = make_graph(engine, "middle")
    middle.add_input("text", str, default="deep")
    middle.add_output("text", str)
    nested = middle.add(inner, name="inner")
    middle.inputs.text > nested.inputs.text
    nested.outputs.text > middle.outputs.text
    outer = make_graph(engine, "outer")
    outer.add_output("out", str)
    outer.add(middle, name="one").outputs.text > outer.outputs.out
    outer.add(middle, name="two", inputs={"text": "other"})
    run = await engine.start(outer, cook_folder=folder, max_parallel=1)
    result = await run.result()
    assert result.outputs == {"out": "deep"}
    assert sorted(CALLS) == ["one/inner/echo", "two/inner/echo"]
    one, two = (run.status(f"{n}/inner/echo").node_uid for n in ("one", "two"))
    assert one != two
    parent = run.status("one/inner").node_uid
    assert one == child_uid(parent, "echo")
    assert run.status(one).node_path == "one/inner/echo"
    assert run.status("one").status == "cooked"
    CALLS.clear()
    await engine.cook(result.cook_path, recook=["one"])
    assert CALLS == ["one/inner/echo"]
    run = await engine.start(outer, target="two/inner", cook_folder=folder)
    await run.result()
    assert CALLS[1:] == ["two/inner/echo"]


async def test_failures_skip_downstream_only(engine, folder):
    graph = chain(engine, "a", "b", "c")
    graph.add("test:echo", name="other", inputs={"text": "x"})

    def fail(inputs, context):
        raise ValueError("broken")

    CONTROL["a"] = fail
    run = await engine.start(graph, cook_folder=folder)
    result = await run.result()
    assert result.status == "failed" and result.outputs == {}
    assert result.errors == {"a": "a: ValueError: broken"}
    trace = run.status("a").traceback
    assert "in fail" in trace and trace.endswith("ValueError: broken")
    [ended] = [
        event
        for event in await events_of(run)
        if event.type == "node_finished" and event.node_path == "a"
    ]
    assert ended.traceback == trace
    assert run.status("b").reason == run.status("c").reason
    assert run.status("b").reason == "upstream_failed"
    assert run.status("other").status == "cooked"
    CONTROL.clear()
    CALLS.clear()
    again = await engine.cook(result.cook_path)
    assert again.status == "cooked" and CALLS == ["a", "b", "c"]


async def test_fail_fast_and_cancel(engine, folder):
    graph = make_graph(engine)
    for name in ("bad", "slow"):
        graph.add("test:echo", name=name, inputs={"text": "x"})
    started = asyncio.Event()

    async def wait(inputs, context):
        started.set()
        await asyncio.Event().wait()

    async def fail(inputs, context):
        await started.wait()
        raise ValueError("no")

    CONTROL.update(slow=wait, bad=fail)
    run = await engine.start(graph, cook_folder=folder, fail_fast=True)
    assert (await run.result()).status == "failed"
    assert run.status("slow").status == "cancelled"

    CONTROL["bad"] = wait
    started.clear()
    run = await engine.start(graph, cook_folder=folder)
    await started.wait()
    await run.cancel()
    assert (await run.result()).status == "cancelled"
    events = await events_of(run)
    assert events[-1].type == "run_finished"
    assert events[-1].status == "cancelled"


async def test_only_one_run_uses_a_cook_graph(engine, folder):
    gate = asyncio.Event()

    async def wait(inputs, context):
        await gate.wait()

    CONTROL["a"] = wait
    cook = engine.prepare(chain(engine, "a"), cook_folder=folder)
    run = await engine.start(cook)
    with pytest.raises(CookLockedError):
        await engine.start(cook)
    with pytest.raises(CookLockedError):
        await engine.start(cook.path)
    with pytest.raises(GraphLockedError):
        cook.node("a").set_input("text", "x")
    with pytest.raises(GraphLockedError):
        run.graph.node("a").set_input("text", "x")
    gate.set()
    await run.result()
    cook.node("a").set_input("text", "x")
    assert (await engine.cook(cook)).outputs == {"out": "x"}


async def test_events_are_numbered_and_replayed(engine, folder):
    async def talk(inputs, context):
        for part in ("one ", "two ", "three"):
            context.stream("text", part)
        await context.log("hi")

    CONTROL["a"] = talk
    run = await engine.start(chain(engine, "a"), cook_folder=folder)
    events = await events_of(run)
    assert [event.seq for event in events] == list(range(1, len(events) + 1))
    assert [event.type for event in events][:3] == [
        "run_started",
        "node_queued",
        "node_started",
    ]
    chunks = [event for event in events if event.type == "node_chunk"]
    assert "".join(event.value for event in chunks) == "one two three"
    assert len(chunks) == 1, "text sent at once is grouped"
    late = [event async for event in run.events(after=3)]
    assert late == events[3:]
    record = await run.record(run.status("a").cook_id)
    assert record.timing.queued_at.endswith("+00:00")
    [entry] = run.cook_graph.data.artifacts.read_log(record.cook_id)
    assert entry["message"] == "hi"


async def test_few_files_are_written(engine, folder, monkeypatch):
    saved = []
    save = SqliteArtifactStore.write_graph
    monkeypatch.setattr(
        SqliteArtifactStore, "write_graph", lambda *args: (saved.append(1), save(*args))
    )
    names = [f"n{number}" for number in range(10)]
    first = await engine.cook(chain(engine, *names), cook_folder=folder)
    data = first.cook_path.with_suffix("")
    assert {path.name for path in data.iterdir()} == {"data.sqlite", "lock"}
    assert not saved, "the cook file did not change since it was created"
    grown = await engine.cook(chain(engine, "a", type="test:grow"), cook_folder=folder)
    assert len(saved) == 1 and "a_more" in grown.cook_path.read_text()


async def test_a_cook_can_start_when_the_events_of_another_end(engine, folder):
    cook = engine.prepare(chain(engine, "a"), cook_folder=folder)
    for _ in range(5):
        await events_of(await engine.start(cook))


async def test_databases_are_closed_between_runs(engine, folder):
    run = await engine.start(chain(engine, "a"), cook_folder=folder)
    await run.result()
    assert await run.record(run.status("a").cook_id)
    data = run.cook_graph.path.with_suffix("")
    assert not list(data.glob("*-wal")), "a server keeps many runs in memory"


async def test_synchronous_nodes(engine, folder):
    graph = chain(engine, "a", type="test:sync-echo")
    run = await engine.start(graph, cook_folder=folder)
    events = await events_of(run)
    assert any(getattr(e, "message", "") == "from a thread" for e in events)


async def test_logs_of_a_thread_that_ends_at_once_are_kept():
    log = []
    session = CookSession(
        uid="u",
        path="a",
        events=SimpleNamespace(emit=lambda *_, **data: log.append(data)),
        adapters=SimpleNamespace(
            clock=FakeClock(),
            inference={},
            embeddings={},
            tokens=None,
            files=None,
            web=None,
        ),
        secrets=set(),
        tools=None,
        encrypted=False,
        privacy=PrivacyRules(),
    )
    thread = threading.Thread(target=session.log, args=("info", "last words"))
    thread.start()
    thread.join()  # The event loop has had no turn since the message.
    session.end()
    await session.pump()
    assert [data["message"] for data in log] == ["last words"]


async def test_hooks(engine, folder):
    graph = make_graph(engine)
    graph.add_output("out", str)
    node = graph.add(
        "test:echo",
        name="a",
        inputs={"text": "x"},
        pre_cook=[limit_seven],
        post_cook=[shout_output],
    )
    node.outputs.text > graph.outputs.out
    first = await engine.cook(graph, cook_folder=folder)
    assert first.outputs == {"out": "FROM HOOK"}
    assert CALLS == ["pre a", "a", "post a False"]
    CALLS.clear()
    assert (await engine.cook(first.cook_path)).outputs == first.outputs
    assert CALLS == [], "hooks do not run on a cache hit"

    def fail(inputs, context):
        raise ValueError("no")

    CONTROL["a"] = fail
    await engine.cook(first.cook_path, recook=["a"])
    assert CALLS[-1] == "post a True"


async def test_hooks_insert_nodes(engine, folder):
    graph = make_graph(engine)
    graph.add_output("out", str)
    a = graph.add("test:echo", name="a", inputs={"text": "hello"})
    b = graph.add("test:echo", name="b", pre_cook=[insert_echo])
    a.outputs.text > b.inputs.text
    b.outputs.text > graph.outputs.out
    CONTROL["b_before"] = lambda inputs, context: f"{inputs.text} inserted"
    run = await engine.start(graph, cook_folder=folder, max_parallel=1)
    result = await run.result()
    assert result.outputs == {"out": "hello inserted"}, result.errors
    assert CALLS == ["a", "hook b", "b_before", "hook b", "b"]
    assert run.graph.node("b_before").spec.generated_by == "b"
    CALLS.clear()
    assert (await engine.cook(result.cook_path)).outputs == result.outputs
    assert CALLS == [], "resuming inserts the node without the hook"


async def test_containers_have_no_hooks(engine):
    graph = make_graph(engine)
    graph.add(chain(engine, "a"), name="box", pre_cook=[limit_seven])
    with pytest.raises(GraphValidationError, match="container has no hooks"):
        graph.validate()


async def test_a_broken_hook_fails_the_node(engine, folder):
    graph = make_graph(engine)
    graph.add("test:echo", name="a", inputs={"text": "x"}, pre_cook=[broken_hook])
    result = await engine.cook(graph, cook_folder=folder)
    assert "hook broke" in result.errors["a"] and CALLS == []


async def test_unsafe_nodes_are_not_repeated(engine, folder):
    graph = make_graph(engine)
    child = chain(engine, "act", type="test:unsafe")
    graph.add(child, name="box")
    cook = engine.prepare(graph, cook_folder=folder)
    await engine.cook(cook)
    run = await engine.start(cook, recook=["box"])
    events = await events_of(run)
    assert CALLS == ["box/act"]
    assert any(getattr(e, "level", "") == "warning" for e in events)
    await engine.cook(cook, recook=["box/act"])
    assert CALLS == ["box/act"] * 2


async def test_interrupted_unsafe_nodes_are_uncertain(engine, folder):
    started = asyncio.Event()

    async def wait(inputs, context):
        started.set()
        await asyncio.Event().wait()

    CONTROL["act"] = wait
    cook = engine.prepare(chain(engine, "act", type="test:unsafe"), cook_folder=folder)
    run = await engine.start(cook)
    await started.wait()
    await run.cancel()
    CONTROL.clear()
    result = await engine.cook(cook)
    assert result.status == "failed" and CALLS == ["act"]
    assert "--recook act" in result.errors["act"]
    result = await engine.cook(cook, recook=["act"])
    assert result.status == "cooked" and CALLS == ["act", "act"]
    assert (await engine.cook(cook)).status == "cooked"


async def test_secrets_never_leak(engine, folder):
    graph = make_graph(engine)
    graph.add_output("out", str)
    node = graph.add("test:leaky", name="a", inputs={"text": "ok"})
    graph.add("test:leaky", name="b", inputs={"text": "fail"})
    node.outputs.text > graph.outputs.out
    run = await engine.start(graph, cook_folder=folder)
    result = await run.result()
    assert result.outputs == {"out": "ok ***"}
    assert "bad key ***" in result.errors["b"]
    assert KEY not in all_text(folder)
    assert KEY not in str(await events_of(run))


async def test_rotating_a_secret_keeps_the_cache(folder):
    engine = make_engine()
    graph = make_graph(engine)
    graph.add("test:leaky", name="a", inputs={"text": "ok"})
    first = await engine.cook(graph, cook_folder=folder)
    environment = engine.service.adapters.environment
    environment.values["OPENROUTER_API_KEY"] = "another"
    run = await engine.start(first.cook_path)
    await run.result()
    assert run.status("a").from_cache


async def test_dynamic_variables_only_in_authored_literals(engine, folder):
    graph = make_graph(engine, context_options={"who": "me", "n": 1})
    graph.add_input("given", str)
    graph.add_output("a", str)
    graph.add_output("b", str)
    a = graph.add("test:echo", name="a", inputs={"text": "hi ${CONTEXT_OPTIONS.who}"})
    b = graph.add("test:echo", name="b")
    graph.inputs.given > b.inputs.text
    a.outputs.text > graph.outputs.a
    b.outputs.text > graph.outputs.b
    text = "${ENV_VAR.OPENROUTER_API_KEY} ${CONTEXT_OPTIONS.who}"
    result = await engine.cook(
        graph,
        inputs={"given": text},
        context_options={"who": "you"},
        cook_folder=folder,
    )
    assert result.outputs == {"a": "hi you", "b": text}


async def test_large_values_go_to_parquet(folder):
    # local imports
    from helpers import FakeEnvironment

    engine = make_engine(environment=FakeEnvironment(DOTTY_INLINE_LIMIT="100"))
    graph = chain(engine, "a", "b", text="x" * 500)
    run = await engine.start(graph, cook_folder=folder)
    result = await run.result()
    assert result.outputs == {"out": "x" * 500}
    record = await run.record(run.status("a").cook_id)
    assert record.outputs["text"]["$ref"].endswith(".parquet")
    events = await events_of(run)
    assert events[-1].outputs["out"]["count"] == 1
    CALLS.clear()
    again = await engine.cook(result.cook_path)
    assert again.outputs == result.outputs and CALLS == []


async def test_bad_arguments(engine, folder):
    graph = make_graph(engine)
    number = graph.add_input("n", int)
    number > graph.add("test:repeat", name="needs").inputs.times
    with pytest.raises(GraphValidationError, match="'n' is required"):
        await engine.cook(graph, cook_folder=folder)
    with pytest.raises(GraphValidationError, match="input 'n'"):
        await engine.cook(graph, inputs={"n": "x"}, cook_folder=folder)
    with pytest.raises(GraphValidationError, match="no input 'm'"):
        await engine.cook(graph, inputs={"m": 1}, cook_folder=folder)
    with pytest.raises(SchedulerNotAvailableError):
        await engine.cook(
            graph, inputs={"n": 1}, scheduler="distributed", cook_folder=folder
        )
    assert not folder.exists()


def test_cook_sync(engine, folder):
    graph = chain(engine, "a")
    assert engine.cook_sync(graph, cook_folder=folder).status == "cooked"


def repeat_graph(engine, name="g", **literals):
    """Return a graph whose inputs go to a required and to an optional input."""
    graph = make_graph(engine, name)
    times, text = graph.add_input("times", int), graph.add_input("text", str)
    graph.add_input("unused", str)
    graph.add_output("out", str)
    node = graph.add("test:repeat", name="node", inputs=literals)
    times > node.inputs.times
    text > node.inputs.text
    node.outputs.text > graph.outputs.out
    return graph


async def test_graph_inputs_are_required_only_by_required_inputs(engine, folder):
    graph = repeat_graph(engine)
    with pytest.raises(GraphValidationError) as error:
        await engine.cook(graph, cook_folder=folder)
    assert error.value.errors == ["graph: input 'times' is required"]
    result = await engine.cook(graph, inputs={"times": 2}, cook_folder=folder)
    assert result.outputs == {"out": "nonenone"}, result.errors
    given = {"times": 2, "text": "a"}
    result = await engine.cook(graph, inputs=given, cook_folder=folder)
    assert result.outputs == {"out": "aa"}


@pytest.mark.parametrize("type_id", ["builtin:graph", "builtin:for-each"])
async def test_nested_graph_inputs_without_a_value(engine, folder, type_id):
    graph = make_graph(engine)
    for name, kind in {"times": int, "text": str}.items():
        graph.add_input(name, kind)
    graph.add_output("out", "any")
    loops = type_id == "builtin:for-each"
    inputs = {"items": [1, 2]} if loops else {}
    box = graph.add(type_id, name="box", inputs=inputs, body=repeat_graph(engine))
    box.outputs.out > graph.outputs.out
    graph.inputs.text > box.inputs.text
    with pytest.raises(GraphValidationError, match="box: input 'times' is required"):
        await engine.cook(graph, inputs={"times": 1}, cook_folder=folder)
    graph.inputs.times > box.inputs.times
    with pytest.raises(GraphValidationError, match="graph: input 'times' is required"):
        await engine.cook(graph, cook_folder=folder)
    result = await engine.cook(graph, inputs={"times": 2}, cook_folder=folder)
    expected = "nonenone"
    assert result.outputs == {"out": [expected] * 2 if loops else expected}


async def test_a_graph_output_of_an_input_without_a_value(engine, folder):
    inner = make_graph(engine, "inner")
    inner.add_output("out", str)
    inner.add_input("text", str) > inner.outputs.out
    graph = make_graph(engine)
    graph.add_output("out", str)
    box = graph.add(inner, name="box")
    after = graph.add("test:echo", name="after")
    box.outputs.out > after.inputs.text
    after.outputs.text > graph.outputs.out
    run = await engine.start(graph, cook_folder=folder)
    result = await run.result()
    assert result.status == "cooked" and result.outputs == {}
    assert run.status("after").reason == "inactive_branch"
