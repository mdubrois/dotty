# Built-in library

Namespace `builtin`, loaded through the same mechanism as any other library.
All start at version `0.1.0`, except `inference` and `agent-loop` (`0.2.0`), with `cache_policy="auto"`,
except `read-file` and `http-get` (`never`), whose source can change between runs.

| Type | Inputs | Outputs | Category |
| --- | --- | --- | --- |
| `text-node` | `text` | `text` | `instruction` |
| `merge-texts` | `texts` (multiple), `separator="\n\n"` | `text` | `context` |
| `merge-list` | `lists` (multiple), `flatten=false` (replace items that are lists by their items) | `items` | `generic` |
| `list-element` | `items`, `index="0"` | `element` | `generic` |
| `read-file` | `file`, `as_json=false`, `decrypt=false`, `key` (secret) | `content` | `context` |
| `save-file` | `content`, `file`, `as_json=false`, `encrypt=false`, `key` (secret) | `path` | `generic` |
| `http-get` | `url`, `headers`, `token` (secret), `timeout_seconds=30` | `text`, `data`, `status` | `context` |
| `http-post` | the same, and `body` | `text`, `data`, `status` | `generic` |
| `python-code` | `code`, and those of the node | those of the node | `generic` |
| `inference` | see below | `text`, `messages`, `tool_calls`, `response`, `usage`, `finish_reason` | `reasoning` |
| `embed-text` | `texts`, `model="mongodb/voyage-4-lite"`, `provider`, `api_key` | `embeddings: list[vector]`, `usage` | `generic` |
| `mcp-list-tools` | `server` | `tools: list[tool_spec]` | `generic` |
| `tool-execution` | `tool_call`, `tools` | `result`, `messages` (one message) | `tool-result` |
| `post-inference` | see below | `text`, `messages` | `reasoning` |
| `context-usage` | `messages`, `model`, `window` | `tokens`, `window`, `ratio`, `by_category` | `control` |
| `compact-context` | see below | `messages`, `usage` | `summary` |
| `agent-loop` | [control-flow.md](control-flow.md) | `text`, `messages`, `steps`, `usage` | `reasoning` |
| `condition`, `for-each`, `graph`, `graph-file` | [control-flow.md](control-flow.md) | same | `control` |

**list-element.** `index` is written as in Python, with or without brackets: `0`, `-1`,
`:1`, `[1:3]`, `::2`. An index gives the element, and fails if there is none; a slice
gives a list. It is parsed, never evaluated.

**python-code.** Cooks the Python written in `code`, which reads `inputs["name"]` and
sets `outputs["name"]`, for the ports that the node declares
([nodes.md](nodes.md#ports-of-a-node)). Outputs are JSON values.

- It runs with the `code` runtime, in a process of its own with both schedulers
  ([execution.md](execution.md#execution-environment)). It is not a sandbox: the code can
  do all that the user of the engine can. What it prints goes to the logs of the node.
- `code` is `verbatim`, so only the author of the graph writes it. `post-inference`
  refuses the type in a `graph-spec`.
- It is `unsafe`, since nothing tells what the code does.
- An encrypted cook refuses it, as it refuses any other program.

**read-file, save-file.** They use `context.services.files`. A relative path starts at
the working folder of the engine, and `~` is the home folder. Files are text in UTF-8.

- `as_json` reads the JSON of the file, or writes any value as JSON with an indent of 4.
  Without it, `content` must be a text to be saved.
- `save-file` makes missing folders, replaces the file at once, and is `idempotent`. A file
  that is replaced keeps its permissions. It is never cached, since the file may have
  changed since.
- `encrypt` and `decrypt` use AES-256-GCM with `key`, 32 bytes in base64 from a variable
  of the server (`openssl rand -base64 32`). The file can be renamed. Reading a file with
  the wrong setting fails with what to change.
- The file is a result that the author asked for, not cook data, so it does not go
  through `Vault`. In a cook that has a cipher, `save-file` without `encrypt` fails.
- A path that comes from a model lets it choose the file. Only connect one on purpose.

**http-get, http-post.** They use `context.services.web`, which sends each request once.

- `data` is the JSON of an answer that declares it, else null. `token` is sent as
  `Authorization: Bearer`. A `body` that is a text is sent as it is, and any other value
  as JSON; a `Content-Type` in `headers` wins.
- An answer that is not a success fails the node. Only a GET follows redirections.
- `http-post` is `unsafe`. Its action begins when the request is sent, and did not happen
  if the server could not be reached or refused it (4xx, except 408).
- Errors name the address without its query, and httpx does not log it.

**inference.** Inputs: `model="anthropic/claude-haiku-5.5"`, `provider="openrouter"`,
`api_key="${ENV_VAR.OPENROUTER_API_KEY}"` (secret), `prompt`, `system`, `messages`,
`tools`, `web_search=true`, `temperature`, `max_tokens`, `response_schema`, `max_retries=2`. At least
one of `prompt` or `messages` is needed; `prompt` is appended after `messages`.
Output `messages` is the full history, including the system message and the reply.
`response` bundles the other outputs, for `post-inference`. Text deltas are
streamed.

The default model is `DEFAULT_MODEL` in `builtin/requests.py`, shared by `inference`,
`agent-loop` and `compact-context`. That of `embed-text` is `DEFAULT_EMBEDDING_MODEL`,
in the same file. `context-usage` has no default: it must measure the model really used.

Every inference node compacts its history automatically when it is too big for the
model. Inputs: `auto_compact=true`, `compact_at=0.8`, `compact_to=0.4`,
`compact_categories`, `compact_model` (default: the same model), `window`. See
[tokens.md](tokens.md#auto-compaction).

**Web search.** With `web_search=true`, the default of `inference` and `agent-loop`,
OpenRouter's server tool `openrouter:web_search` is sent with the other tools. The model
decides whether to search, and OpenRouter runs the search inside the same request, so it
is not a tool call of the graph. Searches are billed in addition to tokens. Queries go to
a search engine, to which `data_collection` and `zdr` do not apply: set
`web_search=false` when they must not leave. A model that cannot use tools needs
`web_search=false` too. Compaction never searches. A node written before this input
existed is upgraded with `web_search=false`.

**Privacy.** `inference`, `agent-loop`, `compact-context` and `embed-text` have two
inputs that choose who may serve the model: `data_collection="allow"` (`deny`: only
providers that do not collect the data) and `zdr=false` (`true`: only providers that
keep nothing). They are sent as `provider` preferences, and not sent at all by default,
so that the settings of the OpenRouter account apply. If no provider of the model
accepts them, the node fails: never retry without them. Nodes that continue an
inference, including compaction with another model, inherit both. A run can also set
them for every request ([interfaces.md](interfaces.md#privacy-of-a-run)).

**OpenRouter adapter.** Base URL `https://openrouter.ai/api/v1`, bearer
authentication, `POST /chat/completions` (streamed with SSE) and
`POST /embeddings` (`model`, `input`; order results by `index`). `GET /models` gives
each model's context window: the smaller of `context_length` and
`top_provider.context_length`. Keep the list for the life of the process. Send
`reasoning_details` back unchanged. Retry 429, 5xx and
connection errors with exponential backoff, honoring `Retry-After`. Never retry once
a chunk has been streamed. Check request and response fields against
https://openrouter.ai/openapi.json, not memory.

**mcp-list-tools.** `server` is either `{"transport": "stdio", "command": ...,
"args": [...], "env_vars": [...]}` or `{"transport": "http", "url": ...,
"token_env_var": ...}`. Both name environment variables and never hold their
values. Each `ToolSpec` records its server so `tool-execution` can call it.

Input `side_effects` maps tool names to `read_only`, `idempotent` or `unsafe`. Tools
not listed are `unsafe`, unless `trust_annotations=true`, which uses the server's
`readOnlyHint` and `idempotentHint`. These are only claims made by the server, so the
default is not to trust them.

**MCP adapter.** Use FastMCP (`from fastmcp import Client`), not the lower-level `mcp`
package.

- Build `StdioTransport` or `StreamableHttpTransport` from `fastmcp.client.transports`
  explicitly. Never pass a raw string or dictionary to `Client`: it can start a
  program.
- `client.list_tools()` already follows pagination.
- Call tools with `raise_on_error=False` and read `is_error`, so a tool's own failure
  is distinct from a transport failure.
- Open one client per server and run, in the engine's process whatever the scheduler,
  shared by all nodes. Close it when the run ends.
- Documentation: https://gofastmcp.com/docs/llms.txt.

**tool-execution.** Calls one tool, from an MCP server or a local
`module:function`. The tool must be in `tools`, and arguments are validated against
its JSON Schema. An unknown tool, bad arguments or a tool error yields a result with
`is_error=true` that the model can read; a transport failure fails the node. Follows
the side-effect rules of [cooking.md](cooking.md#side-effects).

**post-inference.** A generator that creates the nodes following a model's answer.
Input `response` is normally connected to an inference node:
`answer.outputs.response > after_answer.inputs.response`. Other inputs:
`mode="tool-calls"`, `max_steps=50`, `allowed_types=[]`.

- `tool-calls`: with no tool calls, creates nothing and outputs `text` and `messages`
  from the response. Otherwise it creates one `agent-loop` after itself, connected to
  the response's `messages`, inheriting every other input of the source inference
  except `prompt` and `system`. `text` and `messages` are forwarded to it. `response`
  must come directly from an `inference` node in the same graph; anything else is a
  validation error.
- `graph-spec`: parses the response text as `{"nodes", "edges", "outputs"}` and adds
  it as a patch. `outputs` maps `text`, and optionally `messages`, to generated
  ports. Every type, at any depth, must be in `allowed_types`; hooks, `execution` and
  dynamic variables are rejected, because the content comes from a model.

**compact-context.** Compacts a list of messages. Inputs: `messages`, `model`,
`provider`, `api_key`, `window`, `compact_at=0.8`, `compact_to=0.4`, `categories`,
`strategy="summarize"` (or `truncate`), `keep_last=4`, `extra_tokens=0` (tokens of the
request that are not in `messages`). Rules in [tokens.md](tokens.md#compaction).
