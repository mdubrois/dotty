# system imports
import json
import sqlite3

# third-party imports
import httpx
import pytest

# local imports
from dotty import GraphValidationError
from helpers import (
    CALLS,
    KEY,
    LOOKUP,
    MODEL,
    FakeEnvironment,
    all_text,
    events_of,
    make_engine,
    make_graph,
    models,
    reply,
    sent,
)

CHAT = "/chat/completions"


def ask(engine, tools=None, **inputs):
    """Return a graph with a question, an answer and what follows it."""
    graph = make_graph(engine)
    graph.add_output("text", str)
    node = graph.add(
        "builtin:inference",
        name="answer",
        inputs={"model": MODEL, "prompt": "question", "tools": tools or [], **inputs},
    )
    after = graph.add("builtin:post-inference", name="after_answer")
    node.outputs.response > after.inputs.response
    after.outputs.text > graph.outputs.text
    return graph


async def test_two_step_tool_conversation(engine, folder, api):
    reasoning = [{"type": "reasoning.encrypted", "data": "x==", "index": 0}]
    route = api.post(CHAT).mock(
        side_effect=[
            reply(
                calls=[
                    ("1", "lookup", '{"city": "Paris"}'),
                    ("2", "lookup", '{"city": "nowhere"}'),
                ],
                reasoning=reasoning,
            ),
            reply(calls=[("3", "lookup", '{"town": 1}'), ("4", "no", "{}")]),
            reply("It is sunny."),
        ]
    )
    run = await engine.start(
        ask(engine, tools=[LOOKUP], system="be nice"), cook_folder=folder
    )
    result = await run.result()
    assert result.outputs == {"text": "It is sunny."}, result.errors
    assert sorted(CALLS) == ["lookup Paris", "lookup nowhere"]
    second, third = sent(route, 1)["messages"], sent(route, 2)["messages"]
    assert [m["role"] for m in second] == [
        "system",
        "user",
        "assistant",
        "tool",
        "tool",
    ]
    assert second[2]["reasoning_details"] == reasoning
    assert second[2]["tool_calls"][0]["function"]["arguments"] == ('{"city": "Paris"}')
    assert second[3]["content"] == "sunny in Paris"
    assert "no such city" in second[4]["content"]
    assert "Invalid arguments" in third[6]["content"]
    assert "Unknown tool" in third[7]["content"]
    assert run.status("after_answer_agent/0/tools/0/call").status == "cooked"
    assert run.status("after_answer_agent").usage.input_tokens == 20
    spent = run.usage().spent
    assert (spent.total.input_tokens, spent.total.output_tokens) == (30, 15)
    assert spent.total.cost == 1.5 and set(spent.per_model) == {MODEL}
    assert (await events_of(run))[-1].usage.spent == spent
    assert KEY not in all_text(folder)
    assert KEY not in str(await events_of(run))

    CALLS.clear()
    run = await engine.start(result.cook_path)
    again = await run.result()
    assert again.outputs == result.outputs
    assert route.call_count == 3 and CALLS == []
    assert run.usage().spent.total.input_tokens == 0
    assert run.usage().from_cache.total == spent.total


async def test_replies_are_never_resolved(engine, folder, api):
    text = "${ENV_VAR.OPENROUTER_API_KEY}"
    api.post(CHAT).mock(return_value=reply(text))
    result = await engine.cook(ask(engine), cook_folder=folder)
    assert result.outputs == {"text": text}
    assert KEY not in all_text(folder)


async def test_long_loops_store_each_message_once(engine, folder, api):
    calls = [
        reply(calls=[(str(i), "lookup", f'{{"city": "city {i}"}}')]) for i in range(50)
    ]
    api.post(CHAT).mock(side_effect=[*calls, reply("done")])
    graph = make_graph(engine)
    graph.add_output("text", str)
    graph.add_output("steps", int)
    loop = graph.add(
        "builtin:agent-loop",
        name="agent",
        inputs={"model": MODEL, "prompt": "go", "tools": [LOOKUP], "max_steps": 50},
    )
    loop.outputs.text > graph.outputs.text
    loop.outputs.steps > graph.outputs.steps
    result = await engine.cook(graph, cook_folder=folder)
    assert "max_steps" in result.errors["agent"]
    # Raising max_steps continues from the last iteration.
    data = json.loads(result.cook_path.read_text())
    data["nodes"][0]["inputs"]["max_steps"] = 51
    result.cook_path.write_text(json.dumps(data))
    CALLS.clear()
    result = await engine.cook(result.cook_path)
    assert result.outputs == {"text": "done", "steps": 51}
    assert CALLS == ["lookup city 49"]
    database = sqlite3.connect(result.cook_path.with_suffix("") / "data.sqlite")
    [(stored,)] = database.execute("SELECT count(*) FROM messages")
    assert stored == 1 + 50 + 50 + 1
    records = database.execute("SELECT data FROM records").fetchall()
    database.close()
    assert len(records) > 100
    for (text,) in records:
        record = json.loads(text)
        assert "content" not in json.dumps(record["outputs"].get("messages"))
        assert '"role"' not in json.dumps(record["outputs"])


async def test_request_options(engine, folder, api):
    route = api.post(CHAT).mock(return_value=reply("{}"))
    schema = {"type": "object"}
    graph = ask(engine, temperature=0.5, max_tokens=50, response_schema=schema)
    await engine.cook(graph, cook_folder=folder)
    body = sent(route)
    assert body["temperature"] == 0.5 and body["max_tokens"] == 50
    assert body["response_format"]["json_schema"]["schema"] == schema
    assert body["stream"] is True
    header = route.calls[0].request.headers["authorization"]
    assert header == f"Bearer {KEY}"


def searches(route):
    """Tell, for every request, whether the model could search the web."""
    tools = [sent(route, i).get("tools", []) for i in range(route.call_count)]
    return [{"type": "openrouter:web_search"} in found for found in tools]


@pytest.mark.parametrize(
    ("inputs", "expected"),
    [({}, True), ({"web_search": True}, True), ({"web_search": False}, False)],
)
async def test_web_search(engine, folder, api, inputs, expected):
    route = api.post(CHAT).mock(return_value=reply("yes"))
    graph = make_graph(engine)
    for name in ("inference", "agent-loop"):
        inputs = {"model": MODEL, "prompt": "question", **inputs}
        graph.add(f"builtin:{name}", name=name.replace("-", "_"), inputs=inputs)
    result = await engine.cook(graph, cook_folder=folder)
    assert result.status == "cooked", result.errors
    assert searches(route) == [expected, expected]
    if not expected:
        assert "tools" not in sent(route)


@pytest.mark.parametrize("web_search", [True, False])
async def test_the_agent_after_an_inference_keeps_web_search(
    engine, folder, api, web_search
):
    calls = [("1", "lookup", '{"city": "Paris"}')]
    route = api.post(CHAT).mock(side_effect=[reply(calls=calls), reply("done")])
    graph = ask(engine, tools=[LOOKUP], web_search=web_search)
    result = await engine.cook(graph, cook_folder=folder)
    assert result.outputs == {"text": "done"}, result.errors
    assert searches(route) == [web_search, web_search]
    assert len(sent(route)["tools"]) == 1 + web_search


async def test_an_agent_continues_the_conversation_of_another(engine, folder, api):
    thought = [{"type": "reasoning.text", "text": "think", "signature": "s"}]
    search = [{"type": "reasoning.encrypted", "id": "rs_1", "data": "search"}]
    route = api.post(CHAT).mock(
        side_effect=[
            reply(calls=[("1", "lookup", '{"city": "Paris"}')], reasoning=thought),
            reply("It is sunny.", reasoning=search),
            reply("Take a hat."),
        ]
    )
    graph = make_graph(engine)
    common = {"model": MODEL, "tools": [LOOKUP]}
    first = graph.add(
        "builtin:agent-loop",
        name="first",
        inputs={**common, "system": "be nice", "prompt": "Weather?"},
    )
    second = graph.add(
        "builtin:agent-loop", name="second", inputs={**common, "prompt": "So?"}
    )
    first.outputs.messages > second.inputs.messages
    result = await engine.cook(graph, cook_folder=folder)
    assert result.status == "cooked", result.errors
    messages = sent(route)["messages"]
    roles = ["system", "user", "assistant", "tool", "assistant", "user"]
    assert [message["role"] for message in messages] == roles
    assert messages[2]["tool_calls"][0]["id"] == messages[3]["tool_call_id"] == "1"
    assert messages[2]["reasoning_details"] == thought
    assert messages[4]["reasoning_details"] == search
    assert (messages[0]["content"], messages[5]["content"]) == ("be nice", "So?")


async def test_retries(engine, folder, api):
    clock = engine.service.adapters.clock
    route = api.post(CHAT).mock(
        side_effect=[
            httpx.Response(429, headers={"retry-after": "7"}, json={}),
            httpx.ConnectError("down"),
            reply("ok"),
        ]
    )
    result = await engine.cook(ask(engine), cook_folder=folder)
    assert result.outputs == {"text": "ok"} and route.call_count == 3
    assert [s for s in clock.sleeps if s >= 1] == [7.0, 2.0]


async def test_no_retry_after_streaming_began(engine, folder, api):
    broken = 'data: {"choices": [{"delta": {"content": "partial"}}]}\n\n'
    route = api.post(CHAT).mock(return_value=httpx.Response(200, text=broken))
    run = await engine.start(ask(engine), cook_folder=folder)
    result = await run.result()
    assert route.call_count == 1 and "interrupted" in result.errors["answer"]
    usage = run.status("answer").usage
    assert usage.estimated and usage.output_tokens == 2


async def test_errors_of_the_provider(engine, folder, api):
    route = api.post(CHAT).mock(
        return_value=httpx.Response(
            401, json={"error": {"code": 401, "message": f"bad key {KEY}"}}
        )
    )
    result = await engine.cook(ask(engine), cook_folder=folder)
    assert "bad key ***" in result.errors["answer"] and route.call_count == 1
    assert KEY not in all_text(folder)


async def test_missing_usage_is_estimated(engine, folder, api):
    api.post(CHAT).mock(return_value=reply("hello you", usage=None))
    run = await engine.start(ask(engine), cook_folder=folder)
    await run.result()
    usage = run.status("answer").usage
    assert usage.estimated and usage.input_tokens and usage.output_tokens


async def test_inference_needs_a_question(engine, folder, api):
    graph = make_graph(engine)
    graph.add("builtin:inference", name="a", inputs={"model": MODEL})
    result = await engine.cook(graph, cook_folder=folder)
    assert "at least one of prompt" in result.errors["a"]
    with pytest.raises(GraphValidationError, match="'model' is required"):
        graph.add("builtin:context-usage", name="b", inputs={"messages": []})
        graph.validate()


async def test_default_model(engine, folder, api):
    route = api.post(CHAT).mock(return_value=reply("hello"))
    graph = make_graph(engine)
    graph.add("builtin:inference", name="a", inputs={"prompt": "hi"})
    result = await engine.cook(graph, cook_folder=folder)
    assert not result.errors
    assert sent(route)["model"] == "anthropic/claude-haiku-5.5"


async def test_default_embedding_model(engine, folder, api):
    route = api.post("/embeddings").mock(
        return_value=httpx.Response(
            200, json={"data": [{"index": 0, "embedding": [0.5]}]}
        )
    )
    graph = make_graph(engine)
    graph.add("builtin:embed-text", name="a", inputs={"texts": ["hi"]})
    result = await engine.cook(graph, cook_folder=folder)
    assert not result.errors
    assert sent(route)["model"] == "mongodb/voyage-4-lite"


async def test_post_inference_must_follow_an_inference(engine):
    graph = make_graph(engine)
    graph.add_input("response", "inference_response")
    after = graph.add("builtin:post-inference", name="after")
    graph.inputs.response > after.inputs.response
    with pytest.raises(GraphValidationError, match="directly from"):
        graph.validate()


def written(nodes, **more):
    return json.dumps({"nodes": nodes, "outputs": {"text": "say.outputs.text"}, **more})


async def test_graphs_written_by_a_model(engine, folder, api):
    api.post(CHAT).mock(
        return_value=reply(
            written(
                [
                    {
                        "name": "word",
                        "type": "builtin:text-node",
                        "inputs": {"text": "bonjour"},
                    },
                    {"name": "say", "type": "test:echo"},
                ],
                edges=[{"source": "word.outputs.text", "target": "say.inputs.text"}],
            )
        )
    )
    graph = ask(engine)
    after = graph.node("after_answer")
    after.set_input("mode", "graph-spec")
    after.set_input("allowed_types", ["builtin:text-node", "test:echo"])
    result = await engine.cook(graph, cook_folder=folder)
    assert result.outputs == {"text": "bonjour"}, result.errors
    assert CALLS == ["after_answer_say"]


SAY = {"name": "say", "type": "test:echo", "inputs": {"text": "x"}}


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("hello", "JSON"),
        (written([{**SAY, "type": "test:unsafe"}]), "allowed_types"),
        (written([{**SAY, "hooks": {"pre_cook": ["a:b"]}}]), "hooks"),
        (written([{**SAY, "execution": {"env": {"A": "b"}}}]), "execution"),
        (
            written([{**SAY, "inputs": {"text": "${ENV_VAR.HOME}"}}]),
            "dynamic variables",
        ),
        (
            written(
                [
                    {
                        **SAY,
                        "type": "builtin:graph",
                        "body": {"nodes": [{"name": "a", "type": "test:unsafe"}]},
                    }
                ]
            ),
            "say/a",
        ),
    ],
)
async def test_what_a_model_may_not_write(engine, folder, api, text, problem):
    api.post(CHAT).mock(return_value=reply(text))
    graph = ask(engine)
    after = graph.node("after_answer")
    after.set_input("mode", "graph-spec")
    after.set_input("allowed_types", ["test:echo", "builtin:graph"])
    result = await engine.cook(graph, cook_folder=folder)
    assert problem in result.errors["after_answer"]


async def test_embeddings(engine, folder, api):
    route = api.post("/embeddings").mock(
        return_value=httpx.Response(
            200,
            json={
                "data": [
                    {"index": 1, "embedding": [0.3, 0.4]},
                    {"index": 0, "embedding": [0.123456789, 0.2]},
                ],
                "usage": {"prompt_tokens": 7, "total_tokens": 7},
            },
        )
    )
    graph = make_graph(engine)
    graph.add_output("vectors", "list[vector]")
    node = graph.add(
        "builtin:embed-text", name="embed", inputs={"texts": ["a", "b"], "model": MODEL}
    )
    node.outputs.embeddings > graph.outputs.vectors
    run = await engine.start(graph, cook_folder=folder)
    first = await run.result()
    assert first.outputs["vectors"][1] == pytest.approx([0.3, 0.4])
    assert run.usage().spent.total.input_tokens == 7
    files = all_text(first.cook_path.with_suffix(""))
    assert "0.123" not in files and ".parquet" in files
    again = await engine.cook(first.cook_path)
    assert again.outputs == first.outputs and route.call_count == 1


async def test_two_inferences_do_not_share_an_answer(engine, folder, api):
    route = api.post(CHAT).mock(side_effect=[reply("one"), reply("two")])
    graph = make_graph(engine)
    for name in "ab":
        graph.add(
            "builtin:inference", name=name, inputs={"model": MODEL, "prompt": "same"}
        )
    await engine.cook(graph, cook_folder=folder)
    assert route.call_count == 2


# Compaction


def history(count, size=400):
    """Return messages of about ``size / 4`` tokens each."""
    return [
        {
            "role": "assistant" if i % 2 else "user",
            "content": f"{i:03} " + "x" * (size - 4),
            "category": "context",
        }
        for i in range(count)
    ]


def talk(engine, messages, **inputs):
    """Return a graph in which an inference receives a history."""
    graph = make_graph(engine)
    graph.add_input("history", "list[message]")
    graph.add_output("text", str)
    graph.add_output("messages", "list[message]")
    node = graph.add(
        "builtin:inference",
        name="answer",
        inputs={"model": MODEL, "prompt": "next", **inputs},
    )
    graph.inputs.history > node.inputs.messages
    node.outputs.text > graph.outputs.text
    node.outputs.messages > graph.outputs.messages
    return graph


async def test_auto_compaction(engine, folder, api):
    api.get("/models").mock(return_value=models(window=2000))
    route = api.post(CHAT).mock(side_effect=[reply("short summary"), reply("answer")])
    messages = history(16)
    run = await engine.start(
        talk(engine, messages),
        inputs={"history": messages},
        cook_folder=folder,
        max_parallel=1,
    )
    result = await run.result()
    assert result.outputs["text"] == "answer", result.errors
    assert run.status("answer_compact").status == "cooked"
    assert run.status("answer_compact").category == "summary"
    assert searches(route) == [False, True]
    body = sent(route)["messages"]
    assert "short summary" in body[0]["content"]
    assert [m["content"][:3] for m in body[-5:-1]] == ["012", "013", "014", "015"]
    size = sum(len(m["content"]) // 4 + 4 for m in body)
    assert size <= 0.4 * 2000
    assert run.usage().spent.total.input_tokens == 20
    edges = {(e.source, e.target) for e in run.graph.spec.edges}
    assert ("answer_compact.outputs.messages", "answer.inputs.messages") in edges
    run = await engine.start(result.cook_path)
    again = await run.result()
    assert again.outputs == result.outputs and route.call_count == 2
    assert run.status("answer_compact").from_cache


async def test_compacted_once_in_an_agent_loop(engine, folder, api):
    api.get("/models").mock(return_value=models(window=2000))
    route = api.post(CHAT).mock(
        side_effect=[
            reply("the summary"),
            reply(calls=[("1", "lookup", '{"city": "Paris"}')], usage=(700, 9)),
            reply("done", usage=(730, 5)),
        ]
    )
    graph = make_graph(engine)
    graph.add_input("history", "list[message]")
    graph.add_output("text", str)
    loop = graph.add(
        "builtin:agent-loop",
        name="agent",
        inputs={"model": MODEL, "prompt": "go", "tools": [LOOKUP]},
    )
    graph.inputs.history > loop.inputs.messages
    loop.outputs.text > graph.outputs.text
    run = await engine.start(graph, inputs={"history": history(18)}, cook_folder=folder)
    result = await run.result()
    assert result.outputs == {"text": "done"}, result.errors
    assert route.call_count == 3
    paths = [status.node_path for status in run.status().nodes.values()]
    assert [path for path in paths if "compact" in path] == [
        "agent/0/inference_compact"
    ]


async def test_no_compaction_when_it_fits(engine, folder, api):
    api.post(CHAT).mock(return_value=reply("answer"))
    messages = history(4)
    run = await engine.start(
        talk(engine, messages), inputs={"history": messages}, cook_folder=folder
    )
    await run.result()
    assert len(run.graph.nodes) == 1


async def test_overflow_does_not_call_the_model(engine, folder, api):
    route = api.post(CHAT).mock(return_value=reply("answer"))
    graph = make_graph(engine)
    graph.add(
        "builtin:inference",
        name="a",
        inputs={"model": MODEL, "prompt": "x" * 900, "window": 100},
    )
    result = await engine.cook(graph, cook_folder=folder)
    assert "window" in result.errors["a"] and route.call_count == 0


async def test_unknown_window_only_warns(engine, folder, api):
    api.get("/models").mock(return_value=httpx.Response(404, json={}))
    api.post(CHAT).mock(return_value=reply("answer"))
    run = await engine.start(ask(engine), cook_folder=folder)
    assert (await run.result()).status == "cooked"
    messages = [getattr(e, "message", "") for e in await events_of(run)]
    assert any("is unknown" in message for message in messages)


async def compact(engine, folder, messages, **inputs):
    graph = make_graph(engine)
    graph.add_input("messages", "list[message]")
    graph.add_output("out", "list[message]")
    node = graph.add(
        "builtin:compact-context",
        name="compact",
        inputs={"model": MODEL, "window": 1000, **inputs},
    )
    graph.inputs.messages > node.inputs.messages
    node.outputs.messages > graph.outputs.out
    return await engine.cook(graph, inputs={"messages": messages}, cook_folder=folder)


async def test_truncation_keeps_what_is_protected(engine, folder):
    messages = history(12)
    messages[0]["role"] = "system"
    messages[1]["category"] = "instruction"
    call = {"id": "1", "name": "lookup", "arguments": "{}"}
    messages[3]["tool_calls"] = [call]
    messages[4] |= {"role": "tool", "tool_call_id": "1"}
    result = await compact(engine, folder, messages, strategy="truncate", keep_last=2)
    kept = [m.content[:3] for m in result.outputs["out"]]
    assert kept[:2] == ["000", "001"] and kept[-2:] == ["010", "011"]
    assert ("003" in kept) == ("004" in kept)
    assert all(m.context_tokens is None for m in result.outputs["out"])


async def test_long_tool_results_are_shortened(engine, folder):
    messages = history(2)
    messages[0]["tool_calls"] = []
    messages.append({"role": "tool", "tool_call_id": "9", "content": "y" * 8000})
    result = await compact(engine, folder, messages, strategy="truncate")
    last = result.outputs["out"][-1].content
    assert "characters removed" in last and len(last) < 1600


async def test_compaction_that_is_impossible(engine, folder):
    messages = [m | {"category": "instruction"} for m in history(20)]
    result = await compact(engine, folder, messages, strategy="truncate")
    error = result.errors["compact"]
    assert "instruction" in error and "limit is 800" in error


async def test_summaries_in_chunks(engine, folder, api):
    api.get("/models").mock(return_value=models(window=1000))
    route = api.post(CHAT).mock(return_value=reply("sum"))
    messages = history(40)
    result = await compact(engine, folder, messages)
    assert result.status == "cooked", result.errors
    assert route.call_count > 3
    for index in range(route.call_count):
        size = sum(len(m["content"]) for m in sent(route, index)["messages"])
        assert size / 4 < 1000


async def test_context_usage(engine, folder):
    graph = make_graph(engine)
    graph.add_output("ratio", float)
    graph.add_output("by_category", "dict[str, int]")
    node = graph.add(
        "builtin:context-usage",
        name="measure",
        inputs={"messages": history(2), "model": MODEL, "window": 1000},
    )
    node.outputs.ratio > graph.outputs.ratio
    node.outputs.by_category > graph.outputs.by_category
    result = await engine.cook(graph, cook_folder=folder)
    assert result.outputs == {"ratio": 0.208, "by_category": {"context": 208}}


async def test_the_key_is_only_needed_to_cook(folder, api):
    # local imports
    from helpers import FakeEnvironment

    api.post(CHAT).mock(return_value=reply("ok"))
    engine = make_engine(environment=FakeEnvironment())
    result = await engine.cook(ask(engine), cook_folder=folder)
    assert "OPENROUTER_API_KEY is not set" in result.errors["answer"]


@pytest.mark.parametrize("steps", ["5", "none", "0"])
async def test_max_steps_from_an_option(engine, folder, api, steps):
    api.post("/chat/completions").mock(return_value=reply("yes"))
    graph = make_graph(engine)
    inputs = {"model": MODEL, "prompt": "go", "max_steps": "${CONTEXT_OPTIONS.n}"}
    graph.add("builtin:agent-loop", name="agent", inputs=inputs)
    result = await engine.cook(graph, cook_folder=folder, context_options={"n": steps})
    if steps == "5":
        assert result.status == "cooked", result.errors
    else:
        assert result.errors["agent"].startswith("agent: Invalid value")
        assert "max_steps" in result.errors["agent"]


@pytest.mark.parametrize("name", ["inference", "embed-text"])
@pytest.mark.parametrize("ending", ["\n", "\nmore", "é"])
async def test_a_key_is_never_quoted(folder, api, name, ending):
    engine = make_engine(environment=FakeEnvironment(OPENROUTER_API_KEY=KEY + ending))
    refusal = httpx.Response(401, json={"error": {"message": f"{KEY} is wrong"}})
    routes = [
        api.post(path).mock(return_value=refusal)
        for path in ("/chat/completions", "/embeddings")
    ]
    graph = make_graph(engine)
    inputs = {"prompt": "hi"} if name == "inference" else {"texts": ["hi"]}
    graph.add(f"builtin:{name}", name="ask", inputs={"model": MODEL, **inputs})
    run = await engine.start(graph, cook_folder=folder)
    result = await run.result()
    assert result.status == "failed"
    assert KEY not in all_text(folder) + str(await events_of(run)) + str(result.errors)
    calls = [call for route in routes for call in route.calls]
    assert len(calls) == (ending == "\n")
    if calls:
        assert calls[0].request.headers["authorization"] == f"Bearer {KEY}"
