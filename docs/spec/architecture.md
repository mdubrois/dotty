# Architecture

Hexagonal architecture. Dependencies point inward only.

```text
src/dotty/
  __init__.py          Public API re-exports; nothing else is public
  postgres.py          PostgresStore and schema_sql, for the extra postgres
  api.py               Python facade: Graph, load_graph, Engine
  bootstrap.py         Composition root: the only place that wires adapters
  domain/              Pure logic. No I/O, no asyncio, no clock, no os.environ
    identity.py        Node uids
    models.py          Pydantic models: GraphSpec, NodeSpec, EdgeSpec, PortSpec...
    messages.py        Message, ToolSpec, ToolCall, ToolResult, InferenceResponse
    node.py            Node base classes and register_node
    port_types.py      Port type names and compatibility rules
    topology.py        The only module that imports networkx
    dynamic_variables.py Dynamic variable parsing and substitution
    usage.py           TokenUsage, usage totals, context measurement
    cook_key.py        Cache key computation
    versioning.py      Semver rules and conform chains
    services.py        Requests and replies of context.services
    events.py          Event models
    errors.py          Exception hierarchy
  application/         Use cases. Imports domain only
    ports/             Protocols implemented by outbound adapters
    graph.py           Building graphs in Python
    validation.py      Checks a description against the registry
    orchestrator.py    Decides what cooks next
    scope.py           State of one graph body while it cooks
    cook_node.py       Finds the result of a node: cache, or cook it
    bindings.py        Where the inputs of a node come from
    leaf_cook.py       One cook of one node: hooks, code, checks, record
    stopwatch.py       How long a node waits and cooks
    cook_session.py    Logs, streamed text, usage and services of one cook
    event_log.py       Numbers, stores and follows events
    hooks.py           Loads and calls module:function references
    value_codec.py     Moves messages and large values out of records
    expansion.py       Applies patches and insertions (control-flow.md)
    cook_graph.py      Duplicates a design graph into a cook graph
    run_service.py     Prepares, starts and finds runs
    run.py             One run: query, stream and cancel it
    past_runs.py       Shows cook graphs and finished runs from what is stored
    conform_service.py
    graph_files.py     Loads a graph, with the files of its graph-file nodes
    graph_check.py     Describes an unfinished graph, for editors
    registry.py        Node types by (type_id, version)
  adapters/
    inbound/cli.py     The dotty command
    inbound/http.py    FastAPI app (optional extra: server)
    inbound/web/       The web page that it serves: app.js starts it, state.js is
                       what it shows, view.js draws, changes.js edits, panels.js
                       and cards.js describe, documents.js opens and saves,
                       cooking.js runs
    outbound/          openrouter.py, mcp_client.py, cook_repository.py,
                       filesystem_store.py, sqlite_store.py, value_store.py,
                       vault.py, aes_cipher.py, postgres/ (the Postgres store),
                       library_loader.py, system_clock.py, environment.py, local_files.py,
                       httpx_client.py, schedulers/
  runner/              Child-process entry points: python -m dotty.runner, and
                       code_node.py for the code written in a node
  builtin/             The built-in library: library.json and one file per node type
tests/
  unit/  integration/  contract/  fixtures/
examples/              Graphs, a library and an MCP server, shown in docs/human.md
tools/                 capture_examples.py makes the images of docs/human.md
docs/
  human.md  agent.md   Guides for people and for agents
  images/  spec/
```

Rules:

- `domain` may import only the standard library, `pydantic`, `networkx` and
  `semver`.
- `application` imports `domain`. It never imports `adapters`.
- `builtin` nodes import `domain` only and reach the outside world through
  `context.services`. They follow the same rules as third-party libraries.
- Enforce these rules with `import-linter` contracts in `pyproject.toml`.
- Never create a directory called `lib/` or `build/`; `.gitignore` excludes them.

Outbound ports, each a `typing.Protocol` in `application/ports/`:

| Port | Purpose | Adapters |
| --- | --- | --- |
| `inference_provider` | Chat completion, streaming, context window of a model | OpenRouter |
| `embedding_provider` | Text embeddings | OpenRouter |
| `tool_client` | List and call tools | MCP through FastMCP, local Python callable |
| `artifact_store` | Cook files, cook records, cache lookup, logs, run events | SQLite (default), filesystem, Postgres |
| `scheduler` | Run the code of one leaf node somewhere, and return its logs, chunks and result | in-process, out-of-process |
| `library_source` | Discover node types | Folder loader |
| `file_access` | Text files that nodes read and write, encrypted or not | Local files |
| `web_client` | Web requests of nodes, each sent once | httpx |
| `clock` | Wall and monotonic time | System; fake in tests |
| `environment` | Read environment variables | `os.environ`; fake in tests |
| `value_store` | Large values, messages and vectors, by reference | Parquet files, or rows of Postgres; messages in the artifact store |
| `cipher` | Encrypt the data of a cook, given by the caller | AES-256-GCM |
| `token_counter` | Estimate tokens in messages | 4 characters per token |

## Dependencies

- Runtime: `pydantic>=2.7`, `networkx>=3.3`, `httpx`, `fastmcp>=4,<5`, `semver>=3`,
  `pyarrow` (Parquet files for large values), `jsonschema` (tool arguments are checked
  against the JSON Schema of the tool before calling it; `fastmcp` needs it anyway),
  `cryptography` (encrypted cook data; `fastmcp` needs it anyway).
- Extra `server`: `fastapi`, `uvicorn`.
- Extra `postgres`: `psycopg[binary]>=3.3`, the driver of the Postgres store. Synchronous,
  like the methods of the stores.
- Dev: `pytest`, `pytest-asyncio`, `respx`, `ruff`, `black`, `import-linter`.
- Only Python 3.14 is supported; `.python-version` selects it for uv and CI.
- Do not add a runtime dependency without recording why in this list.

A `CookRef` finds a cook graph: the `Path` of its file, or its `UUID` in a database.
`CookRepository` creates, reads and deletes cook graphs; only the holder of the lock
changes one, through `ArtifactStore.write_graph`.

networkx is used for cycle detection, topological order, ancestors and
descendants. The Pydantic models are the source of truth; build the `DiGraph` from
them when needed and never expose it in the public API.
