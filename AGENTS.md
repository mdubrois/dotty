# AGENTS.md

Dotty is a Python library for building and cooking graphs of AI nodes. A graph is
itself a node, so graphs nest to any depth. Nodes have typed inputs and outputs, cook in
parallel where possible, cache their results and stream their progress.

- Repository: https://github.com/mdubrois/dotty
- Python 3.14 only; package and import name `dotty`

To use Dotty rather than change it, read [docs/agent.md](docs/agent.md): how to write a
graph in JSON and how to cook it from Python. [docs/human.md](docs/human.md) shows every
example graph.

This file holds the rules that apply to every change. The full specification is in
[docs/spec/](docs/spec/). **Read the file for the area you are changing before writing
code.** "Must" is a requirement. If code and specification disagree, fix the code or
change the specification in the same commit. If something is not specified, choose the
simplest behavior that breaks no rule.

## Specification

| Working on | Read |
| --- | --- |
| Layers, folders, outbound ports, dependencies | [architecture.md](docs/spec/architecture.md) |
| Node classes, uids, ports, edges, messages, categories | [nodes.md](docs/spec/nodes.md) |
| Python graph API, JSON format | [graphs.md](docs/spec/graphs.md) |
| Semver, conforming old graphs and nodes | [versioning.md](docs/spec/versioning.md) |
| Cook graphs, resuming, status, cache, side effects, hooks, dynamic variables | [cooking.md](docs/spec/cooking.md) |
| Schedulers, interpreters, environment, child processes | [execution.md](docs/spec/execution.md) |
| Containers, generators, for-each, agent-loop, condition | [control-flow.md](docs/spec/control-flow.md) |
| Each built-in node, OpenRouter, MCP | [builtin-library.md](docs/spec/builtin-library.md) |
| Token usage, context size, compaction | [tokens.md](docs/spec/tokens.md) |
| Third-party node libraries | [libraries.md](docs/spec/libraries.md) |
| Cook records, large values, encryption, timing, events | [storage-and-events.md](docs/spec/storage-and-events.md) |
| CLI, Python run API, HTTP | [interfaces.md](docs/spec/interfaces.md) |
| Milestones, and what not to build | [build-plan.md](docs/spec/build-plan.md) |

## Vocabulary

Use these words, with these meanings, in code, docs and events.

| Term | Meaning |
| --- | --- |
| node type | A reusable definition, identified by `namespace:type-name`, e.g. `builtin:inference` |
| node | An instance of a node type inside a graph, with a `name` unique in its graph and a `uid` unique everywhere |
| graph | A node that contains nodes and edges |
| port | One typed input or output attribute of a node |
| edge | A connection from one port to another |
| cook | Execute a node. Never "run" or "execute" a node in identifiers |
| recook | Force a node to cook again, ignoring its cached result |
| design graph | A graph as its author wrote it. Never cooked directly, never modified by a cook |
| cook graph | The duplicate of a design graph that is actually cooked, with its own `uid`, file and data |
| run | One execution over a cook graph, identified by `run_id`. A cook graph can have several |
| scheduler | Where node code runs: `in-process`, `out-of-process` or `distributed` |
| orchestrator | Decides which node cooks next. Not called a scheduler |
| cook record | The stored result of cooking one node, identified by `cook_id` |
| library | A folder of node types sharing one namespace |
| conform | Upgrade a stored node or graph description to a newer version |
| generator | A node that adds nodes after itself in its parent graph while cooking |
| token | A unit of model text, counted in usage. Never used for `${...}` |
| dynamic variable | A `${...}` expression replaced by a value when a node cooks |
| category | A label on a node saying what kind of context it produces |

## Naming

| Thing | Rule | Example |
| --- | --- | --- |
| Functions, variables, modules, ports, JSON keys | `snake_case` | `merge_texts.py`, `tool_calls` |
| Classes | `PascalCase` (the only place it is allowed) | `MergeTexts` |
| Node type names | lowercase words separated by `-` | `merge-texts` |
| Node type ids | `:` between namespace and name | `builtin:merge-texts` |
| Namespaces | `snake_case`, equal to the library name | `my_library` |
| Node names | `snake_case`, starting with a letter, unique in their graph | `draft_answer` |
| Node paths | `/` between levels; for-each iterations are numbers | `research/loop/0/summarize` |
| Cook files | design file stem, `-cook-`, local time | `graph-task-A-cook-2026-01-31-14-05-09.json` |
| Port references | `node.inputs.port`, `node.outputs.port` | `topic.outputs.text` |

`graph`, `inputs` and `outputs` are reserved and cannot be node names.
Never use camelCase, including in JSON.

## Rules never to break

- Dependencies point inward: `adapters` → `application` → `domain`. `domain` does no
  I/O. Built-in nodes reach the outside only through `context.services`.
- Cooking never modifies a design graph, and cook graphs never share a cache.
- Never resolve `${...}` in values from an edge, a model, a tool or a generator.
- A secret never appears in a cook record, log, event, error or graph file.
- Never repeat an `unsafe` node unless the caller names it.
- Never write an embedding in a cook record.
- With a cipher, nothing readable reaches the disk or the logs: write cook data only
  through `Vault`.
- Never use `eval`, `exec` or `shell=True`.
- Never create a directory called `lib/` or `build/`; `.gitignore` excludes them.

## Coding rules

- Use 4 spaces for indentation. No tabs.
- Keep line length under 88 characters where possible.
- Use `snake_case` for functions and variables, `PascalCase` for classes.
- Docstring for all public functions and classes.
- Avoid wildcard imports.
- Use f-strings for string interpolation.
- Prefer list/dict comprehensions over `map`/`filter` when readability is better.
- Avoid mutable default arguments.
- Use type hints consistently, including for return types.
- Avoid line breaks when they are not required.
- Keep functions short and focused; prefer composition over long monolithic functions.
- Do not reinvent the wheel: use the existing functions as much as possible.
- Group and order imports: standard library first, then third-party, then local. A
  comment precedes each group:

```python
# system imports
import json

# third-party imports
import httpx

# local imports
from dotty.domain.errors import DottyError
```

`from __future__ import annotations` goes before the groups, without a comment. Ruff
writes the comments, and Black joins lines that fit: do not do either by hand.

## Code standards

- Google Python Style Guide, with these exceptions: docstrings use Sphinx fields
  (`:param x:`, `:returns:`, `:raises X:`), not Google sections; types go in
  annotations, not docstrings.
- Every public module has a docstring too.
- Black formats; Ruff lints and sorts imports. Do not use `ruff format`. Line length
  is 88 for both, target `py314`.
- Ruff rules: `E`, `F`, `W`, `I`, `N`, `B`, `UP`, `D`, `ANN`, `ASYNC`, `S`, `RUF`,
  `C4`, `C90` (complexity of at most 10), `ISC001` and `PLR0915` (at most 50
  statements), with pydocstyle convention `pep257`. Ignore `UP040`, `UP046` and
  `UP047`: annotations are read at run time. Ignore `S101`, `D` and `ANN` in
  tests.
- Pydantic for all data that crosses a boundary: descriptions, ports, events, cook
  records, HTTP bodies. Prefer `frozen=True`. Services and port handles are plain
  classes.
- All exceptions derive from `DottyError`. Messages include the node path and
  what to do. Never swallow an exception silently.
- Use the `logging` module, never `print`. Only the CLI writes to stdout.
- Never block the event loop: use async clients or `asyncio.to_thread`.
- Use `asyncio.TaskGroup` for structured concurrency; leave no orphan tasks.

## Tests

- pytest, with `asyncio_mode = "auto"`. No network and no API key: mock OpenRouter
  with `respx`, and test MCP with an in-memory
  `fastmcp.FastMCP` server, plus one test over stdio.
- Unit tests cover `domain` and `application` with in-memory fakes. Contract tests
  run one suite against every adapter of a port. Integration tests use real files
  and processes.
- Tests of the Postgres store need `TEST_DATABASE_URL`, and `TEST_POOLER_URL` for the same
  database through PgBouncer in transaction mode. They are skipped without them.
- Use the fake clock and `asyncio.Event`, never `sleep`, to test timing and
  parallelism.
- Skip Ruby, Go and Rust tests when the tool is not installed; a Python script used
  as a `file` node always tests the protocol.
- Every node type tests its cook, its validation errors and its conform steps. Every
  bug fix starts with a failing test.
- Every graph in `examples/graphs` has a section and an image in `docs/human.md`. After
  changing one, run `uv run python tools/capture_examples.py <name>`.

## Commands

```bash
uv sync --all-extras
uv run pytest
uv run ruff check --fix .
uv run black .
uv run lint-imports
uv run dotty cook examples/graphs/explainer.json --input topic=tides
DOTTY_GRAPHS_DIR=examples/graphs \
  uv run uvicorn --factory dotty.adapters.inbound.http:create_app
```

Before finishing any task, `pytest`, `ruff check`, `black --check` and
`lint-imports` must all pass. Build with `hatchling`; commit `uv.lock`.
