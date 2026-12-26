# Schedulers and execution environment

## Schedulers

The scheduler says where the code of leaf nodes runs.

| Scheduler | Behavior |
| --- | --- |
| `in-process` (default) | In the engine's own process |
| `out-of-process` | In worker processes, separate from the engine, up to `max_parallel` at once |
| `distributed` | Reserved. Raises `SchedulerNotAvailableError` before anything cooks |

- It is the `scheduler` field of `execution`, on any node or graph. The first of these
  that is set wins: the CLI or API argument, the node, its nearest parent that sets
  it, then `in-process`. The argument therefore applies to every node of the run.
- `out-of-process` keeps a pool of Python workers (`python -m dotty.runner`) and
  reuses them, because starting Python and importing the dependencies takes most of a
  second. Start workers only when needed. A worker serves one interpreter, environment
  and working directory, and cooks one node at a time.
- If a worker dies, its node fails and the worker is replaced. A timeout or
  cancellation kills the worker. Stop all workers when the run ends.
- Services stay in the engine. When node code in a worker uses `context.services`, the
  call goes to the engine over the protocol below. So all nodes share the same MCP
  connections, and a stateful MCP server works the same with both schedulers.
- Secrets go through stdin, never through arguments.
- With `in-process`, a node in another language, or with a different Python
  interpreter, still starts that program, because it cannot run inside the engine.
  Everything else stays in one process.
- The orchestrator, containers, hooks and the artifact store always run in the
  engine's process, whatever the scheduler.
- Both schedulers give the same results, events and errors, and pass the same
  contract tests. The scheduler is not part of the cook key, so changing it does not
  invalidate the cache.

An encrypted cook accepts only `in-process`
([storage-and-events.md](storage-and-events.md#encryption)).

## Execution environment

`NodeDefinition` fixes the `runtime` and `entrypoint`. `execution`, on a graph or
node, configures it:

| Field | Meaning |
| --- | --- |
| `scheduler` | See Schedulers above |
| `interpreters` | Path per runtime, e.g. `{"python": "/envs/a/bin/python"}` |
| `env` | Variables to set |
| `inherit_env` | Names of host variables to pass through |
| `working_dir` | Working directory |
| `timeout_seconds` | Kill the node after this time; default none |

| Runtime | Runs |
| --- | --- |
| `host` | Python code, always with the engine's own interpreter. All built-in leaf nodes use this |
| `python` | Python code, with `<interpreter> -m dotty.runner` if a different interpreter is set |
| `code` | The code written in the node: `<python> -P runner/code_node.py`, with the `python` interpreter if set. It only needs Python 3.11, not `dotty` |
| `ruby` | `<ruby> <entrypoint>` |
| `go` | `<go> run <entrypoint>` |
| `rust` | `<cargo> run --quiet --release --manifest-path <entrypoint>` |
| `file` | The executable file itself |

- A child inherits its parent graph's `execution`. `env` and `interpreters` merge
  key by key and the child wins; other fields are replaced when set.
- `host` nodes ignore `interpreters`, so a graph can use a custom Python without
  breaking its built-in nodes. They read variables from `context.env`.
- Library Python nodes default to the `python` runtime. A custom interpreter must
  have `dotty` installed; if not, fail with a message saying so.
- Child processes start with `PATH`, `HOME`, `LANG` and `TMPDIR` only, plus
  `inherit_env` and `env`. Never pass the full host environment.
- Pass arguments as a list. Never use `shell=True`.
- On timeout or cancellation, terminate the whole process group, then kill it after
  5 seconds. In-process synchronous code cannot be killed: mark the node, ignore its
  late result, and recommend `out-of-process` in the error message.

## Child-process protocol

The same for every language: one JSON object per line. A program in another language
gets one `cook` line, then stdin is closed, and it exits after its result. A Python
worker keeps stdin open and handles one `cook` after another.

```text
stdin   {"protocol": 1, "type": "cook", "node_type": "my_library:word-count",
         "inputs": {...}, "output_dir": "...", "context_options": {...},
         "node_uid": "...", "node_path": "...", "run_id": "..."}
stdout  {"type": "log", "level": "info", "message": "..."}
stdout  {"type": "chunk", "port": "text", "value": "..."}
stdout  {"type": "service_call", "id": 1, "service": "...", "method": "...",
         "arguments": {...}}                              Python workers only
stdin   {"type": "service_result", "id": 1, "value": ...}   or "error"
stdout  {"type": "result", "outputs": {...}}
stdout  {"type": "error", "message": "..."}   and optionally "traceback"
```

Exactly one `result` or `error` ends the cook. Each stderr line, and each stdout
line that is not valid JSON, becomes a log event. A non-zero exit without an `error`
line fails the node.

For a Python worker the `cook` line also has `code` (where its class is), `parent_uid`,
`category`, `idempotency_key`, `sources`, `env` and `inline_limit`, and its `result` line
may have `inactive_outputs` and `patch`.

`$file` names a JSON file. A large value (see [storage-and-events.md](storage-and-events.md)) is sent as
`{"$file": "<path>"}` to Python workers, and to other programs whose type declares
`accepts_files`. Other programs receive it inline. A result may contain `$file` only
for a file inside `output_dir`; reject any other path.
