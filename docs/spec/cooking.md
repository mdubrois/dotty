# Cooking

## Design graphs and cook graphs

A graph is designed first, then cooked. Cooking never touches the design file.
Cooking `/library/graph-task-A.json`:

1. Loads and conforms the design graph.
2. Duplicates it with a new root uid, so every node inside gets a new uid too.
3. Writes the duplicate to
   `<cook_folder>/graph-task-A-cook-YYYY-MM-DD-HH-MM-SS.json`.
4. Cooks the duplicate, and stores all its data in the folder of the same name next
   to it ([storage-and-events.md](storage-and-events.md)).

- The cook folder is the `cook_folder` argument, else `DOTTY_COOK_FOLDER`, else
  `./.dotty/cooks`. Create it if missing.
- The time is local. Create the file exclusively; if the name is taken, append `-2`,
  `-3` and so on. A graph built in Python uses its `name` as the stem.
- Relative paths in the graph are made absolute from the design file's folder, since
  the copy lives elsewhere.
- The `cook` object records `design_uid`, `design_path`, `design_version`,
  `created_at` (UTC), `inputs`, `context_options`, `scheduler`, `max_parallel`,
  `data_collection` and `zdr`.
  `ENV_VAR` dynamic variables stay unresolved in it. `scheduler` is null unless it was
  given as an argument, so that a resumed cook still follows the graph's settings.
- The cook file is saved again, atomically, at the end of a run that generated nodes. If
  the process dies before, resuming finds these nodes in the cache.

**Resuming.** A file with a `cook` object is already a cook graph. Cooking it does not
duplicate it: it starts a new run on the same graph, reusing its cache, so only new,
dirty, failed or explicitly recooked nodes cook. Arguments not given come from the
`cook` object; arguments given replace them there.

**Continuing.** Between runs, the design of a cook graph can be replaced by another, for
example with more nodes: `cook_graph.replace_design(graph)`. The cook graph keeps its uid,
file and cache, so nodes that did not change keep their results, and only new and changed
nodes, with those after them, cook in the next run. This is how a discussion goes on: each
turn is an `agent-loop` whose `messages` come from the previous one.

- Nodes are the same if they have the same path, type, settings and inputs: renaming a
  node cooks it again. Putting an earlier design back finds its results again.
- Inputs stored in the `cook` object are kept if the new design has them with the same
  type. The other arguments are kept too.
- `graph-file` nodes take the graph of their file as it is now.
- Nodes can also be added directly, with `cook_graph.graph.add(...)`.

Data is separate per cook graph. Cooking a design graph always starts with an empty
cache and calls the models again; resume the cook file to reuse results. This is
deliberate: never share or copy a cache between cook graphs.

Only one run at a time may use a cook graph. Hold an operating-system lock on a file
in its data folder, which is released if the process dies, and raise
`CookLockedError` when it is taken. In Postgres, the lock is a
[lease](storage-and-events.md#postgres).

## Orchestration

- One asyncio orchestrator per run. When a node finishes, it immediately queues every
  downstream node whose inputs are all settled. Do not cook level by level.
- `max_parallel` limits the leaf nodes cooking at once across the whole run. The default
  is 4; any run can override it. Containers never hold a slot, or nested graphs would
  deadlock.
- Modes: `all`; `target=path` cooks that node and whatever it needs;
  `from_node=path` cooks that node, whatever it needs, and everything downstream.
- During a run only the orchestrator changes the cook graph, by applying the patches of
  generators ([control-flow.md](control-flow.md)). Any other change, including from a
  hook, raises `GraphLockedError`. Between runs the cook graph can be edited.

## Status

`idle`, `dirty`, `queued`, `cooking`, `cooked`, `failed`, `skipped`, `cancelled`.

- `cooked` has a `from_cache` flag. `skipped` has a reason: `inactive_branch` or
  `upstream_failed`.
- `idle` and `dirty` are derived, not stored: the node's current cook key has no
  cook record, and it never cooked (`idle`) or it did (`dirty`).
- A failure skips its downstream nodes; independent branches continue, and the run
  ends `failed`. `fail_fast=True` cancels everything instead.
- A container's status derives from its children: cooking if any is, then failed,
  then cancelled, then cooked.

## Cache

Cooking a node must never recompute upstream nodes that have a valid cook record.
The cook key is the SHA-256 of canonical JSON containing:

- the node uid, type id and type version;
- the types of the ports that the node declares, if it does;
- literal input values after dynamic variable substitution (a `secret` contributes only
  its unresolved dynamic variable, so rotating an API key does not invalidate anything);
- for each edge, the target port and a digest of the value it carries. Digests are
  stored in the cook record, so large values are never read again to compute a key;
- the resolved execution settings except `scheduler` (env names and value digests),
  and hook references;
- for local, non-Python and library nodes, a digest of the source file.

Consequences to preserve and test:

- Recooking a node creates a new `cook_id`. If its output changed, the nodes using it
  are dirty and cook again. **If the output is identical, nothing downstream cooks.**
- `recook_downstream=True` also forces every node downstream of the recooked ones.
- Changing an input dirties only that node and its downstream nodes. Changing it
  back finds the old records again.
- The node uid is in the key, so two identical inference nodes do not share an
  answer.
- Only `cooked` results are cached. Every built-in type is cached, including
  `tool-execution`, except `read-file` and `http-get`. `cache_policy="never"` cooks once in every run.
- `recook=[paths]` forces nodes to cook; recooking a container forces its children,
  except completed `unsafe` tools (see below).

## Side effects

The cache alone does not stop a tool from firing twice: the process can die after the
tool acted and before its result was stored.

- `NodeDefinition.side_effects` and `ToolSpec.side_effects` are `read_only`,
  `idempotent` or `unsafe`. Unknown means `unsafe`. Node types declare theirs, default
  `read_only`; `tool-execution` takes it from the tool. With `acts_through_web`, the
  action begins when a web request other than a GET is sent.
- Before cooking an `idempotent` or `unsafe` node, write a `started` record under its
  cook key and flush it to disk. Replace it with the cook record afterwards.
- When a run finds a `started` record without a result, it cooks `read_only` and
  `idempotent` nodes again. An `unsafe` node becomes `failed` with
  `UncertainOutcomeError`, which says that the action may have happened and names the
  option that repeats it.
- An `unsafe` node that fails after its action began, for example on a timeout or a lost
  connection, is uncertain too: keep the `started` record, so resuming does not repeat
  it. A failure before the action removes the record: invalid arguments, a server that
  cannot be reached, a request that cannot be sent, or a program that cannot be started.
- An `unsafe` node with an unchanged input cooks again only when `recook` names that
  exact node. Recooking its container, or `recook_downstream`, skips it with a
  warning.
- Never retry an `unsafe` node automatically, including after a timeout.
- `context.idempotency_key` is the cook key, for services that accept one.

## Hooks

Each node accepts ordered lists of `pre_cook` and `post_cook` hooks: sync or async
callables taking one `HookContext` with `node`, `graph`, `inputs`, `result` (post
only), `usage` (run totals so far) and `run_id`.

- Containers accept no hooks, because they have no cook record; hook their nodes.
- A node type can declare default hooks (`default_pre_cook`, `default_post_cook`), which run before the node's own hooks and
  are not written in the graph JSON.
- `node` and `graph` are read-only views. A pre hook may replace input values with
  `context.set_input()`, a post hook output values with `context.set_output()`.
  Both are validated.
- Order: resolve dynamic variables, look up the cache, pre hooks, cook, post hooks,
  store. Hooks do not run on a cache hit. Post hooks also run after a failure.
- A pre hook can call `context.insert_before(port, node)` to put one new node on the
  edge entering `port`. The orchestrator applies it: the new node takes over the edge's
  source and is connected to the port. The current node releases its slot, waits, and
  is evaluated again with its new input. A hook can insert once per cook of a node.
- An insertion is stored under the node's original cook key, so resuming applies it
  again without running the hook.
- An inserted node is a generated node: same naming (`<node>_<role>`), uid and
  `generated_by` rules.
- An exception in a hook fails the node.
- Hooks always run in the engine's process. In JSON they are `module:function`
  references; serializing a lambda or local function raises `SerializationError`.

## Dynamic variables

| Dynamic variable | Replaced by |
| --- | --- |
| `${CONTEXT_OPTIONS.name}` | A context option of the run |
| `${ENV_VAR.NAME}` | A variable from the node's effective environment |

- Context options are the graph's own variables. Precedence: values passed to the
  run, then the graph file. Nested graphs inherit them and may set defaults for
  names that are missing.
- Substitution happens when the node cooks. A string that is exactly one
  dynamic variable keeps the option's type; otherwise the value is inserted as
  text. `$${` writes a literal `${`. An unknown name fails the node.
- Dynamic variables are resolved in input literals written in the graph. Output values
  are resolved only on output ports declared `resolve_dynamic_variables=True`, and only
  for `CONTEXT_OPTIONS`.
- **Never resolve `ENV_VAR` anywhere but in authored input literals, and never resolve
  any dynamic variable in values that came through an edge or in literals written by a
  generator.** Otherwise a model could write `${ENV_VAR.SECRET}` and read it. Defaults
  of a node type count as authored, and so do inputs inherited from an authored node,
  directly or through other generated nodes. No built-in node type sets
  `resolve_dynamic_variables`; it is an opt-in for library authors.
- `secret` ports accept only a literal that is one `ENV_VAR` dynamic variable. Their
  values never appear in cook records, logs, events, errors or serialized graphs.
- Using an `ENV_VAR` ending in `_KEY`, `_TOKEN`, `_SECRET` or `_PASSWORD` in a
  non-secret port is a validation error.
