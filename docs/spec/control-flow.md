# Containers and control flow

- `builtin:graph` cooks its body. This is how nodes are encapsulated.
- `builtin:graph-file` cooks the graph of another JSON file as one node. Its input `file`
  is the path; its other ports are the inputs and outputs of that graph, so graphs are
  chained by connecting such nodes.
  - `file` is a path written in the node: no edge and no dynamic variable, because the
    file is read when the graph is loaded, before anything cooks. A relative path is
    looked for in the folder of the graph file that names it, then in
    `DOTTY_GRAPHS_DIR`, else in the working folder. A graph built in Python only uses
    the working folder.
  - The design file keeps the path only, never the contents. The cook file holds the
    contents, with an absolute path: resuming it does not read the file again, so later
    changes to the file only matter to new cook graphs.
  - The context options and execution settings of the file are defaults, as for any
    nested graph, and its relative paths start from its own folder.
  - These are errors: a missing or invalid file, a cook file, graphs that contain each
    other, and a graph with an input named `file`.
  - A generator or a hook cannot add one, at any depth.
- Dynamic composites build their body while running. They implement
  `expand(inputs) -> GraphBody` instead of `cook`. `expand` is pure, so it can be
  repeated cheaply; its children are cached like any node.
- The nodes a dynamic composite builds live inside it.

**Generators.** A generator is a leaf node that adds nodes *after itself, in its
parent graph*. It returns its outputs and a `GraphPatch`:

| Field | Meaning |
| --- | --- |
| `nodes` | New nodes, siblings of the generator |
| `edges` | Edges between the new nodes, or into them |
| `forwards` | Generator output port to generated output port |

- A forwarded output is not settled when the generator is cooked, but when the
  generated port it points to is. Nodes connected to the generator before the run
  therefore wait for the final value and need no rewiring. Forwards may chain. A
  skipped or failed target has the same effect as on an ordinary edge.
- A new edge may start only from the generator, one of its ancestors in the same
  graph, or another node of the patch, and may end only at a node of the patch. This
  keeps the graph acyclic; validate it anyway, and apply a patch entirely or not at
  all.
- Generated names are deterministic: `<generator>_<role>`, plus `_<n>` when there
  are several, e.g. `after_answer_agent`. A name collision fails the generator.
- A new node may set `inherits_from` to an authored or generated sibling, with
  `inherit_inputs` listing the inputs to copy. Literals are copied unresolved, so
  secrets never enter the patch; edges are copied as edges.
- The patch is part of the cook record. A cache hit applies it again without cooking.
  Recooking the generator discards its generated nodes and creates new ones.
- `run.graph` is a read-only view including generated nodes, each marked
  `generated_by`. The cook file contains them, for inspection; the design file never
  does. Loading ignores nodes with that mark: resuming restores them from the cache.

**for-each.** Cooks its body once per element of `items`. It passes its uid down so
that every child is unique ([nodes.md](nodes.md#identity)). The body receives `item`
and `index`; any other body input becomes an input of the node and is given to every
iteration. A body output `x: T` becomes an output `x: list[T]` in item order.
Iterations run in parallel under `max_parallel`, or one by one with
`sequential=true`. An iteration whose output is inactive is left out of the list.

**agent-loop.** Calls a model and its tools until the model stops asking for tools. A
loop of numbered iterations, not a growing chain of nodes: `agent/3/tools/0/call`.

Inputs: those of `inference`, plus `max_steps=50`. Each iteration contains:

1. `tools`: a `for-each` with one `tool-execution` per pending tool call, in parallel;
2. `append`: a `merge-list`, with `flatten=true`, adding the results to the history, in call order;
3. `inference`: the next model call, with auto-compaction like any other.

- The first iteration has no pending calls unless `messages` already ends with a reply
  containing some, in which case the loop starts by executing them.
- It passes only `messages` to the next iteration, so a compacted history stays
  compacted.
- It ends at the first reply without tool calls. Outputs: `text`, `messages`, `steps`,
  `usage` (the sum of its iterations).
- `messages` is the whole conversation: system message, prompt, reasoning, tool calls,
  tool results and answer. Connected to the `messages` of another `agent-loop` or
  `inference`, it continues there: the new `prompt` is added at the end, and a new
  `system` replaces the old one.
- Reaching `max_steps` with calls pending fails the node. Raising `max_steps` and
  resuming continues from the last iteration, because finished iterations are cached.
- Iterations are expanded one at a time, when the previous one is finished.
- The body is fixed in 0.1.

**condition.** Inputs `value`, `operator` and `operand`. Outputs `when_true` and
`when_false` both carry `value`, but only one is active. Operators: `equals`,
`not_equals`, `greater_than`, `less_than`, `contains`, `matches`, `is_empty`,
`is_true`. Never evaluate code from a string.

Inactivity propagates: a node with an inactive input is skipped. A `multiple=True`
port ignores inactive edges and is inactive only when all of them are. So
`merge-texts` and `merge-list` rejoin branches.
