# Dotty for agents

How to write a graph as JSON, and how to build, cook and inspect graphs in Python. For what
the concepts mean and what each example looks like, read [human.md](human.md). To change
Dotty itself, read [AGENTS.md](https://github.com/mdubrois/dotty/blob/main/AGENTS.md).

The Python blocks below are cooked by the tests, in order, from the root of the repository.
They need no API key.

## Procedure

1. Start from the closest file in [examples/graphs](https://github.com/mdubrois/dotty/tree/main/examples/graphs)
   ([list](human.md#try-the-examples)).
2. Look up the ports of the node types you need ([Find ports](#find-ports)). Do not guess
   names.
3. Write the JSON, or build it in Python and save it.
4. Validate with `load_graph(path)`. It cooks nothing and reports every problem at once.
5. Cook it. Nodes that call a model cost money: cook the others first with `target`.
6. Check `result.status`, then `result.errors`.
7. To go on, cook the cook graph, not the design file: finished nodes are not paid twice.

## Write a graph in JSON

This is [hello.json](https://github.com/mdubrois/dotty/blob/main/examples/graphs/hello.json), without its optional keys:

```json
{
  "schema_version": "1.2.0",
  "name": "hello",
  "description": "Join a greeting and a name.",
  "version": "0.1.0",
  "inputs": {"name": {"type": "str"}},
  "outputs": {"text": {"type": "str"}},
  "nodes": [
    {
      "name": "greeting",
      "type": "builtin:text-node",
      "type_version": "0.1.0",
      "inputs": {"text": "Hello"}
    },
    {
      "name": "merge",
      "type": "builtin:merge-texts",
      "type_version": "0.1.0",
      "inputs": {"separator": " "}
    }
  ],
  "edges": [
    {"source": "greeting.outputs.text", "target": "merge.inputs.texts"},
    {"source": "graph.inputs.name", "target": "merge.inputs.texts"},
    {"source": "merge.outputs.text", "target": "graph.outputs.text"}
  ]
}
```

### Keys

| Key | Rule |
| --- | --- |
| `name`, `description`, `version` | Required. `version` is semver |
| `uid` | Omit it in a new graph, and never copy one from another graph |
| `context_options` | Defaults of `${CONTEXT_OPTIONS.name}` |
| `inputs`, `outputs` | Port name to `{"type": ...}`, and maybe `default`, `description`, `label`, `multiple` |
| `nodes[].name` | `snake_case`, unique in its graph, not `graph`, `inputs` or `outputs` |
| `nodes[].type`, `type_version` | `namespace:type-name`, and the version from [Find ports](#find-ports) |
| `nodes[].inputs` | Literal values, by port name |
| `nodes[].body` | The graph inside a `builtin:graph` or `builtin:for-each`: `inputs`, `outputs`, `nodes`, `edges` |
| `nodes[].ports` | The ports that a `builtin:python-code` node declares |
| `cook`, `generated_by`, `forwards` | Written by Dotty in cook files. Never write them |

Unknown keys are errors. The complete format is in [graphs.md](spec/graphs.md).

### Edges

- `source` and `target` are `node.outputs.port` and `node.inputs.port`. Inside a graph, its
  own ports are `graph.inputs.port` (a source) and `graph.outputs.port` (a target).
- An input takes one edge, unless its port is `multiple`, like `texts` of `merge-texts`: it
  then takes many, in the order of `edges`.
- An edge wins over a literal, and a literal over the default.
- Types must match. `any` accepts everything, and `int` goes into `float`. A `list[str]`
  does not go into a `str`: join it first, as `notes` does in
  [compare.json](https://github.com/mdubrois/dotty/blob/main/examples/graphs/compare.json).
- An edge never crosses a level: pass values through the ports of the container.
- No cycles. To loop, use `for-each` or `agent-loop`.

Port types: `str`, `int`, `float`, `bool`, `any`, `list[...]`, `dict[...]`, `message`,
`tool_spec`, `tool_call`, `tool_result`, `usage`, `inference_response`, `vector`, `secret`.

### Which node type

| To | Use | Example |
| --- | --- | --- |
| Hold a text | `text-node` | [hello](https://github.com/mdubrois/dotty/blob/main/examples/graphs/hello.json) |
| Join texts, or rejoin branches | `merge-texts` | [branches](https://github.com/mdubrois/dotty/blob/main/examples/graphs/branches.json) |
| Choose a branch | `condition` | [branches](https://github.com/mdubrois/dotty/blob/main/examples/graphs/branches.json) |
| Transform a value | `python-code` | [for-each](https://github.com/mdubrois/dotty/blob/main/examples/graphs/for-each.json) |
| Repeat for each item | `for-each` | [for-each](https://github.com/mdubrois/dotty/blob/main/examples/graphs/for-each.json) |
| Group nodes, or reuse a file | `graph`, `graph-file` | [nested](https://github.com/mdubrois/dotty/blob/main/examples/graphs/nested.json) |
| Ask a model once | `inference` | [explainer](https://github.com/mdubrois/dotty/blob/main/examples/graphs/explainer.json) |
| Let a model use tools | `mcp-list-tools`, `agent-loop` | [tools](https://github.com/mdubrois/dotty/blob/main/examples/graphs/tools.json) |
| Continue a conversation | `agent-loop`, `messages` to `messages` | [discussion](https://github.com/mdubrois/dotty/blob/main/examples/graphs/discussion.json) |

All are in the namespace `builtin`. The others are in
[builtin-library.md](spec/builtin-library.md).

### Rules of some nodes

- **condition**: only `when_true` or `when_false` is active, and nodes that need the other are
  skipped. `merge-texts` ignores inactive edges, but cooks as soon as one edge is active: do
  not connect a constant text to one that belongs to a branch.
- **for-each**: its input is `items`. The body receives `item` and, if it declares it,
  `index`. A body output `line` of type `str` becomes an output `line` of type `list[str]`.
  Any other body input becomes an input of the node.
- **python-code**: declare the ports in `ports`, read `inputs['name']` and set every
  `outputs['name']` to a JSON value. `code` cannot come from an edge or hold `${...}`. It
  runs with the rights of the user: it is not a sandbox.
- **graph-file**: `file` starts from the folder of the graph that names it. Built in Python,
  it starts from the working folder.
- **inference, agent-loop**: give `prompt`, `messages` or both. `web_search` is `true` by
  default and is billed: set it to `false` if it is not needed.
- **mcp-list-tools**: tools are `unsafe` unless `side_effects` says otherwise, and an
  `unsafe` call is not repeated after a crash. Relative paths in `args` start from the
  working folder.

### Dynamic variables and secrets

- `${CONTEXT_OPTIONS.name}` is a context option, and `${ENV_VAR.NAME}` an environment
  variable. They are replaced only in literals of `nodes[].inputs`, never in values from an
  edge. Write `$${` for a literal `${`.
- Never write a key in a graph. Models read `OPENROUTER_API_KEY` by default, so `api_key`
  can be omitted.

## Find ports

Ask the registry rather than guessing. Container nodes have the ports of their body.

```python
from dotty import Engine

engine = Engine()
node_type = engine.registry.get("builtin:condition")
print(node_type.type_id, node_type.version, node_type.definition.description)
for name, port in node_type.inputs_model.model_json_schema()["properties"].items():
    print("input", name, port)
print("outputs", list(node_type.outputs_model.model_fields))
print([item.type_id for item in engine.registry.all()])
```

With a server, `GET /node-types` gives the same.

## Build a graph in Python

```python
from dotty import Graph, load_graph, save_graph

graph = Graph("greet_all", "Greet every name.", "0.1.0")
graph.add_input("names", list[str])
graph.add_output("greetings", list[str])

body = Graph("one_name", "Greet one name.", "0.1.0")
body.add_input("item", str)
body.add_output("text", str)
greeting = body.add("builtin:text-node", name="greeting", inputs={"text": "Hello"})
merge = body.add("builtin:merge-texts", name="merge", inputs={"separator": " "})
body.connect(greeting.outputs.text, merge.inputs.texts)
body.connect(body.inputs.item, merge.inputs.texts)
body.connect(merge.outputs.text, body.outputs.text)

loop = graph.add("builtin:for-each", name="loop", body=body)
graph.connect(graph.inputs.names, loop.inputs.items)
graph.connect(loop.outputs.text, graph.outputs.greetings)

graph.validate()
save_graph(graph, "greet_all.json")
graph, report = load_graph("greet_all.json")
```

- `source > target` is the same as `graph.connect(source, target)`. Write one per
  statement: `a > b > c` raises an error.
- `connect` and `add` raise at once if the edge or the input is wrong. `validate` also finds
  what is missing.
- `graph.add(other_graph, name="step")` nests a graph.
- `graph.node("loop").set_input("sequential", True)` changes a literal.
- `python-code` takes its ports as
  `ports={"inputs": {"text": {"type": "str"}}, "outputs": {"text": {"type": "str"}}}`.

## Cook and read the result

```python
from dotty import Engine

engine = Engine()
result = engine.cook_sync("greet_all.json", inputs={"names": ["Ada", "Alan"]})
if result.status != "cooked":
    raise SystemExit(result.errors)
print(result.outputs["greetings"])
print(result.cook_path, result.usage.spent.total)
```

- A failed node does not raise: `status` is `failed`, and `errors` maps node paths to
  messages. An invalid graph raises `GraphValidationError`, whose `errors` lists every
  problem.
- `cook_sync` is for code without an event loop. In async code, use `await engine.cook(...)`
  with the same options.
- Options: `inputs`, `context_options`, `cook_folder`, `max_parallel`, `target`,
  `from_node`, `recook`, `recook_downstream`, `fail_fast`, `scheduler`, `data_collection`,
  `zdr`, `cipher`, `owner`. See `Engine.start`.
- `Engine(environment=...)` replaces `os.environ` by any object with `get(name)`, and
  `Engine(inference={"openrouter": fake})` replaces the models in tests.

### Resume, recook and cook a part

Cooking a design graph always starts with an empty cache. Keep the cook graph, or cook
`result.cook_path`, to reuse what is done.

```python
from dotty import Engine, load_graph

engine = Engine()
design, _ = load_graph("examples/graphs/hello.json")
cook_graph = engine.prepare(design, inputs={"name": "Ada"})
engine.cook_sync(cook_graph, target="greeting")
print(engine.cook_sync(cook_graph).outputs)

cook_graph.node("greeting").set_input("text", "Goodbye")
print(engine.cook_sync(cook_graph).outputs)

result = engine.cook_sync(cook_graph, recook=["merge"])
print(engine.cook_sync(result.cook_path, inputs={"name": "Alan"}).outputs)
```

- Nodes are named by path. Levels are separated by `/`, and iterations are numbers:
  `each_word/0/measure`.
- To add nodes after a cook, for example the next turn of a discussion, use
  `cook_graph.graph.add(...)` and `cook_graph.graph.connect(...)`, then cook `cook_graph`.
- An `unsafe` node, such as `python-code` or `http-post`, that was interrupted fails with
  `UncertainOutcomeError`. Repeat it only if that is safe, by naming it in `recook`.

### Keep cooks in Postgres

For servers without a lasting disk. Install `dotty[postgres]`, and put the text that
`schema_sql()` returns in a migration: Dotty never creates its tables.

```python
import os

from dotty import AesGcmCipher, Engine, load_graph
from dotty.postgres import PostgresStore

store = PostgresStore(os.environ["DATABASE_URL"], schema="dotty")
who = {"cipher": AesGcmCipher(bytes.fromhex(os.environ["COOK_KEY"])), "owner": "user-1"}
graph, _ = load_graph("examples/graphs/hello.json")
result = Engine(store=store).cook_sync(graph, inputs={"name": "Ada"}, **who)
cook_uid = result.cook_uid  # keep it: this is how to find the cook graph again

# Later, on any machine: only the new node cooks.
engine = Engine(store=store)
cook_graph = engine.open(cook_uid, **who)
cook_graph.graph.add("builtin:text-node", name="more", inputs={"text": "Hello"})
print(engine.cook_sync(cook_graph).status, cook_uid)

engine.delete_cook(cook_uid, owner="user-1")
print(engine.delete_cooks(owner="user-1"), "others")
```

- `COOK_KEY` is `AesGcmCipher.new_key().hex()`, kept where the database is not.
- `cook_path` is `None`. Cooking `result.cook_uid` directly resumes it as it is.
- `open`, `prepare`, `delete_cook` and `delete_cooks` wait for the database: in async code,
  call them with `asyncio.to_thread`.
- With another owner, or none, the cook graph does not exist: `NotFoundError`.

### Follow a run

```python
import asyncio

from dotty import Engine


async def main() -> None:
    engine = Engine()
    run = await engine.start("examples/graphs/branches.json", inputs={"text": "Hi"})
    async for event in run.events():
        if event.type == "node_finished":
            print(event.node_path, event.status, event.error)
    result = await run.result()
    print(result.outputs, run.status("whisper").status, run.usage().spent.total)


asyncio.run(main())
```

Event types: `run_started`, `node_queued`, `node_started`, `node_log`, `node_chunk` (streamed
text), `nodes_added`, `node_finished`, `run_finished`. `await run.cancel()` stops the run.

## From the command line

```bash
uv run dotty cook examples/graphs/hello.json --input name=Ada
uv run dotty cook examples/graphs/for-each.json --input 'words=["a", "bc"]' --json
```

An input of type `str` is plain text, and any other type is JSON. Outputs go to stdout as
JSON; progress and the path of the cook file go to stderr. Exit codes: 0 cooked, 1 a node
failed, 2 invalid graph or arguments, 130 cancelled. All options are in
[interfaces.md](spec/interfaces.md#command-line), with the HTTP API.

## When something fails

| Message or symptom | Do |
| --- | --- |
| `there is no input 'x' (a, b)` | Use one of the names in parentheses |
| `the target accepts one edge only` | Join the values first with `merge-texts` or `merge-list` |
| `both ports must be in the same graph` | Pass the value through the ports of the container |
| A node is `skipped`, reason `inactive_branch` | Normal after a `condition` |
| A node is `skipped`, reason `upstream_failed` | Read the error of the node before it |
| `UncertainOutcomeError` | See [Resume](#resume-recook-and-cook-a-part) |
| `CookLockedError` | Another run uses this cook graph: wait for its end. In Postgres, after a crash, try again for up to a minute |
| `CookChangedError` | Another machine changed this cook graph: `engine.open` it again |
| `LeaseLostError` | Another run took over, or the cook was deleted: this one stopped |
| `StoreError` | The database cannot be reached, or its tables are missing |
| An answer never changes | It comes from the cache: name the node in `recook` |
