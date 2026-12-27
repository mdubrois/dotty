# Graphs

## Building graphs in Python

```python
from dotty import Engine, Graph

graph = Graph(name="explainer", description="Explain a topic.", version="0.1.0")
graph.add_input("topic", str)
graph.add_output("answer", str)

question = graph.add(
    "builtin:text-node",
    name="question",
    inputs={"text": "Answer in ${CONTEXT_OPTIONS.language}. Explain:"},
)
prompt = graph.add("builtin:merge-texts", name="prompt")
answer = graph.add(
    "builtin:inference",
    name="answer",
    inputs={"model": "${CONTEXT_OPTIONS.model}"},
)

question.outputs.text > prompt.inputs.texts
graph.inputs.topic > prompt.inputs.texts
prompt.outputs.text > answer.inputs.prompt
answer.outputs.text > graph.outputs.answer


async def main() -> None:
    """Cook the graph and print its progress."""
    engine = Engine()
    run = await engine.start(
        graph,
        inputs={"topic": "tides"},
        context_options={
            "language": "French",
            "model": "<openrouter-model-id>",
        },
        cook_folder="/cooks",
        scheduler="in-process",
        max_parallel=4,
    )
    async for event in run.events():
        print(event.type, event.node_path)
    result = await run.result()
    print(result.outputs["answer"])
```

- `source > target` is shorthand for `graph.connect(source, target)`, which is the
  primary API. Implement `__gt__` on port handles only. It returns the created edge
  or raises; the edge raises `TypeError` in `__bool__`, so `a > b > c` fails with a
  clear message.
- Ruff rule `B015` flags bare comparisons. Disable it for `examples/` and `tests/`
  only; library code uses `connect()`.
- A `Graph` can be added to another graph with `graph.add(child_graph, name=...)`.
- `engine.start()` accepts a `Graph`, a path, or a `CookGraph`. The first two follow
  the rules of [cooking.md](cooking.md) for design and cook files.
- `Engine` also offers `await engine.cook(...)`, which starts a run and returns its
  result, and `engine.cook_sync(...)` for callers without an event loop.
- To cook step by step, keep the same cook graph so that its cache is reused:

```python
async def cook_in_steps(engine: Engine, graph: Graph) -> None:
    """Cook one node, change an input, then cook the rest."""
    cook_graph = engine.prepare(graph, cook_folder="/cooks")
    await engine.cook(cook_graph, inputs={"topic": "tides"}, target="prompt")
    cook_graph.node("answer").set_input("temperature", 0.2)
    await engine.cook(cook_graph)
```

- To add nodes after those that already cooked, change `cook_graph.graph`, or give a whole
  new design with `cook_graph.replace_design(graph)` ([cooking.md](cooking.md)):

```python
async def ask_again(engine: Engine, cook_graph: CookGraph) -> None:
    """Add a turn to a discussion, without asking the first one again."""
    graph = cook_graph.graph
    turn = graph.add("builtin:agent-loop", name="turn_2", inputs={"prompt": "Why?"})
    graph.connect(graph.node("turn_1").outputs.messages, turn.inputs.messages)
    await engine.cook(cook_graph)
```

## Graph description (JSON)

`Graph.to_json()`, `Graph.from_json()`, `load_graph(path)` and `save_graph(path)`
use this format. A round trip must be lossless and key order stable.

```json
{
  "schema_version": "1.2.0",
  "uid": "6f1c1a0e-3b0f-4c53-9d0e-0b8a6f0f7d21",
  "name": "explainer",
  "description": "Explain a topic.",
  "version": "0.1.0",
  "context_options": {"language": "English", "model": "<openrouter-model-id>"},
  "execution": {"scheduler": "in-process", "env": {}, "interpreters": {}},
  "inputs": {"topic": {"type": "str"}},
  "outputs": {"answer": {"type": "str"}},
  "nodes": [
    {
      "name": "question",
      "type": "builtin:text-node",
      "type_version": "0.1.0",
      "inputs": {"text": "Answer in ${CONTEXT_OPTIONS.language}. Explain:"}
    },
    {
      "name": "prompt",
      "type": "builtin:merge-texts",
      "type_version": "0.1.0"
    },
    {
      "name": "answer",
      "type": "builtin:inference",
      "type_version": "0.2.0",
      "description": "Write the final explanation.",
      "category": "reasoning",
      "inputs": {"model": "${CONTEXT_OPTIONS.model}"},
      "hooks": {"pre_cook": [], "post_cook": ["my_package.hooks:record_cost"]}
    }
  ],
  "edges": [
    {"source": "question.outputs.text", "target": "prompt.inputs.texts"},
    {"source": "graph.inputs.topic", "target": "prompt.inputs.texts"},
    {"source": "prompt.outputs.text", "target": "answer.inputs.prompt"},
    {"source": "answer.outputs.text", "target": "graph.outputs.answer"}
  ]
}
```

- A port has a `type`, and may have a `label`, a `description`, a `default` and
  `multiple` ([nodes.md](nodes.md#ports-and-edges)).
- A `builtin:graph-file` node has its path in `inputs.file`, and no `body` except in a
  cook file ([control-flow.md](control-flow.md)).
- Container nodes (`builtin:graph`, `builtin:for-each`) add a `body` object with
  `inputs`, `outputs`, `nodes` and `edges`.
- Optional node keys: `description`, `category`, `color`, `ports`, `inputs`, `hooks`,
  `execution`, `cache_policy`, `body`. Omit defaults when writing.
- A graph or a body may have `groups`, after `edges`: nodes shown together, each with a
  `name`, the `nodes` it holds, and maybe a `description` and a `color`. A node is in one
  group at most. Groups have no effect on cooking.
- A graph or a body may have `positions`, last: `[x, y]` in pixels for the card of a
  node, by name, or of `graph.inputs` and `graph.outputs`. They only serve editors.
- `schema_version` 1.2.0 added `color`, `ports`, `groups` and `positions`.
- A cook file has the same format plus a `cook` object ([cooking.md](cooking.md)).
- Loading reports all validation errors at once, each with its node path.
- Publish the JSON Schema with `GraphSpec.model_json_schema()`.
