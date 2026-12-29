# dotty

A Python library for building and cooking graphs. A graph is itself a
node, so graphs nest to any depth. Nodes have typed inputs and outputs, cook in
parallel where possible, cache their results and stream their progress.

Python 3.14, on macOS or Linux.

![Two graphs open in tabs of the web page, showing an agent with weather tools](docs/images/tabs.png)

| You are | Read |
| --- | --- |
| A person | [docs/human.md](docs/human.md): Dotty explained with ten graphs, in images |
| An AI agent that uses Dotty | [docs/agent.md](docs/agent.md): writing graphs in JSON, and the Python API |
| Changing Dotty itself | [AGENTS.md](AGENTS.md) and [docs/spec/](docs/spec/) |

## Try it

```bash
uv sync --all-extras
uv run dotty cook examples/graphs/hello.json --input name=Ada    # needs no API key
uv run python examples/shout.py                                  # neither does this

echo 'OPENROUTER_API_KEY=...' > .env          # ignored by git
uv run --env-file .env dotty cook examples/graphs/capital.json
uv run --env-file .env dotty cook examples/graphs/explainer.json --input topic=tides
```

The graphs name their model in a context option:
`--context-option model=<openrouter-model-id>` replaces it. A node that names no model
uses `anthropic/claude-haiku-5.5`, or `mongodb/voyage-4-lite` to embed.

Models can search the web, which OpenRouter bills per search: set the input `web_search`
of `inference` and `agent-loop` to `false` to prevent it.

Dotty does not read `.env` itself: `uv run --env-file` does, or export the
variable.

## Design graphs and cook graphs

Cooking never changes the graph file. It duplicates it in the cook folder
(`--cook-folder`, else `DOTTY_COOK_FOLDER`, else `./.dotty/cooks`) and
stores every result next to the copy. Cook the copy to resume it: nodes that are
already cooked come from its cache, and no model is called again.

You can also add nodes to a graph that already cooked, and cook only those. A discussion
with a model is such a graph: one `agent-loop` per question, each taking the `messages` of
the one before. See [Continue a discussion](#continue-a-discussion).

## In Python

```python
from dotty import Engine, Graph

graph = Graph("hello", "Join two texts.", "0.1.0")
graph.add_input("name", str)
graph.add_output("text", str)
hello = graph.add("builtin:text-node", name="hello", inputs={"text": "Hello"})
merge = graph.add("builtin:merge-texts", name="merge", inputs={"separator": " "})
hello.outputs.text > merge.inputs.texts
graph.inputs.name > merge.inputs.texts
merge.outputs.text > graph.outputs.text

print(Engine().cook_sync(graph, inputs={"name": "Ada"}).outputs["text"])
```

`engine.start()` returns a run with `events()`, `status()`, `usage()` and `cancel()`.
To write your own node types, see
[examples/libraries/text_tools](examples/libraries/text_tools) and
[docs/spec/libraries.md](docs/spec/libraries.md).

## Postgres, Vercel and Neon

The Postgres store keeps cook graphs and all their data in a database, and nothing on the
disk. A cook started on one machine can be resumed on another.

1. Install the extra: `dotty[postgres]`.
2. Put the tables in your own migrations. Dotty never creates them:

   ```bash
   python -c 'from dotty.postgres import schema_sql; print(schema_sql("dotty"))'
   ```

   Apply it with the role that owns your schema. The role of the application only needs
   `USAGE` on the schema, and `SELECT`, `INSERT`, `UPDATE` and `DELETE` on its tables.
3. Give the store to the engine:

   ```python
   import os

   from dotty import AesGcmCipher, Engine
   from dotty.postgres import PostgresStore

   engine = Engine(store=PostgresStore(os.environ["DATABASE_URL"], schema="dotty"))
   result = await engine.cook(graph, cipher=AesGcmCipher(key), owner="user-1")
   result.cook_uid  # keep it in your own tables, to open the cook again
   ```

On Vercel with Neon:

- **Connection string:** use the *pooled* one in the application, whose host contains
  `-pooler`, as Neon gives it, with `sslmode=require` and `channel_binding=require`. Use the direct one for migrations.
- **Time limit:** a function that is stopped loses no finished node. Cook the same
  `cook_uid` again to go on. `CookLockedError` lasts up to a minute after a crash: try
  again. An `unsafe` tool that was interrupted is not repeated by itself.
- **Your tables:** `dotty.cooks` has the stable columns `id` and `owner`. Deleting a row
  deletes the whole cook, and you can refer to it with a foreign key.
- **Users:** `Engine(environment=...)` gives an engine its own variables, such as the API
  key of a user, instead of `os.environ`.
- **Size:** Dotty and its dependencies take about 270 MB on Linux, of which `pyarrow` is
  186 MB. Vercel allows 500 MB for a Python function.

[The specification](docs/spec/storage-and-events.md#postgres) has the details.

## Web page

```bash
DOTTY_ALLOW_INLINE_GRAPHS=1 \
  uv run --env-file .env uvicorn --factory dotty.adapters.inbound.http:create_app
```

Open http://127.0.0.1:8000, then drop a graph file on the page, for example
`examples/graphs/explainer.json`, or start from scratch. Each graph opens in its own tab,
and keeps cooking while you look at another:

1. In the **Nodes** tab, drag a node to the graph, or click it. Or press Tab over the graph
   and type a part of its name.
2. Pull a line from an output to an input. *new input* and *new output* add ports to the
   graph itself.
3. Click a node to set its inputs, rename it or delete it. Click a line to disconnect it.
   Names are corrected when you press Enter: `My Node` becomes `my_node`.
4. In the **Settings** tab, set the inputs, context options, interpreters and environment.
5. **Save** writes in the file you opened, whose path is in the header, and **Run** cooks it. Each node shows its status, time
   and result; click it for its complete result, logs and error.

### Continue a discussion

1. Add an **agent-loop**, write its *Prompt*, and press **Run**.
2. Add another **agent-loop**, pull a line from the *Messages* output of the first to the
   *Messages* input of the new one, and write the next *Prompt*.
3. Press **Continue**, the highlighted button: only the new node cooks. The others
   show *Cooked, from cache*. **Run** would ask every question again, in a new cook.

The clock button lists past cooks, even after the server restarted: choose one to see its
graph, with the status and results of each node, and to continue it.

### More

Drag a node to move it, and the background to move the graph. Scroll to zoom.
Right-click a node to cook, copy or delete it, and the background to paste there. A pasted
node keeps its settings, not its connections.

To chain graphs, add a **graph-file** node for each and choose its file: the inputs and
outputs of that graph become those of the node. Double-click it to see inside.

Only Chrome, Edge and similar browsers can write in the file you opened: others download a
copy. The path is shown if the file is in the folder where the server started, or in
`DOTTY_GRAPHS_DIR` if it is set; otherwise only its name is.

**Save +1** keeps the file and saves a new version next to it: `agent-loop.json`, then
`agent-loop.v001.json`, `agent-loop.v002.json`. The first time, the browser asks for the
folder.

Nodes for data: **list-element** (`0`, `-1`, `[:1]`), **read-file**, **save-file**,
**http-get** and **http-post**. To encrypt files, put a key in `.env`, then set the *Key*
of the node to `${ENV_VAR.DOTTY_FILE_KEY}`:

```bash
echo "DOTTY_FILE_KEY=$(openssl rand -base64 32)" >> .env
```

| Key | Action |
| --- | --- |
| Tab | Search a node by name and add it where the pointer is |
| F | Center the selected node, or show everything |
| U | Inside a graph, go up to the graph that contains it |
| Delete | Remove the selected node or line |
| Ctrl + B | Show or hide the left panel |
| Ctrl + A | Show or hide the right panel, when a node is selected |
| Ctrl/Cmd + C, V | Copy the selected node, paste it |
| Ctrl/Cmd + S | Save in the same file |
| Ctrl/Cmd + Shift + S | Save in another file |
| Ctrl/Cmd + Z, with Shift | Undo, redo |

`DOTTY_ALLOW_INLINE_GRAPHS=1` lets the page send its graph. It
also lets anyone who can reach the server run programs on this computer. To use your
own node types, list their folders in `DOTTY_LIBRARY_PATH`, separated by `:`.

## HTTP

The same server has an API, described in
[docs/spec/interfaces.md](docs/spec/interfaces.md#http). `DOTTY_GRAPHS_DIR` is the
folder of the graphs that requests can name.

```bash
DOTTY_GRAPHS_DIR=examples/graphs \
  uv run uvicorn --factory dotty.adapters.inbound.http:create_app
```

## Security

- **The server has no authentication.** Keep the server on `127.0.0.1`, which is the
  default. It only answers to `localhost`. To use another name, add it to
  `DOTTY_ALLOWED_HOSTS`, with commas between names.
- Loading a library runs its code, and a graph can start programs. Use only libraries
  and graphs that you trust.
- The cook folder holds every prompt, answer and tool result, so it may contain
  sensitive data. API keys are never written there.
- To encrypt it, give each cook a cipher. Resuming the cook file needs the same key,
  which you must keep elsewhere:

  ```python
  from dotty import AesGcmCipher

  key = AesGcmCipher.new_key()
  await engine.cook(graph, cipher=AesGcmCipher(key))
  ```

  Models still receive the data readable. To use only providers that do not collect it,
  or that keep nothing, add `data_collection="deny"` or `zdr=True` to `cook`. The cook
  fails if the model has no such provider. Tools also receive readable data, and files that your own nodes
  write are not encrypted ([details](docs/spec/storage-and-events.md#encryption)).

## Development

[AGENTS.md](AGENTS.md) has the rules, and [docs/spec/](docs/spec/) the specification.

```bash
uv run pytest
uv run ruff check .
uv run black --check .
uv run lint-imports
```
