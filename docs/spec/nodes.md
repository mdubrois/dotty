# Nodes

Schemas are Pydantic models with `extra="forbid"`. A node type declares its
metadata, an inputs model, an outputs model and a `cook` method.

```python
from pydantic import BaseModel

from dotty import CookContext, Node, NodeDefinition, register_node


class ShoutInputs(BaseModel):
    """Inputs of the shout node."""

    text: str
    mark: str = "!"


class ShoutOutputs(BaseModel):
    """Outputs of the shout node."""

    text: str


@register_node
class Shout(Node[ShoutInputs, ShoutOutputs]):
    """Uppercase a text."""

    definition = NodeDefinition(
        name="shout",
        description="Uppercase a text and append a mark.",
        version="0.1.0",
        category="generic",
    )

    async def cook(
        self, inputs: ShoutInputs, context: CookContext
    ) -> ShoutOutputs:
        """Cook the node.

        :param inputs: Validated input values.
        :param context: Services, logging and streaming for this cook.
        :returns: The uppercased text.
        """
        await context.log("shouting")
        return ShoutOutputs(text=inputs.text.upper() + inputs.mark)
```

- `name`, `description` and `version` are mandatory. `version` is strict semver.
- The namespace comes from the library, not from the node.
- There is no separate notion of parameters: everything configurable is an input.
  An input takes its value from an edge, else a literal, else its default. A
  required input with none of these is a validation error.
- An input of a graph without a default is required only if an edge takes it to a
  required input of a node, at any depth. Otherwise it may have no value: the edges that
  leave it are then ignored, so the inputs after it take their literal or default. A
  graph output fed only by such an input is inactive.
- `cook` may be `async def`, or `def`, which is run in a worker thread.
- `cook` must not mutate its inputs, the graph or `os.environ`.
- `CookContext` provides `log()`, `stream()` (partial output), `services`, `env`,
  `context_options`, `node_uid`, `parent_uid`, `node_path`, `run_id`, `is_cancelled` and
  `sources` (the path and category of the node connected to each input).
- `port_field(default, multiple=..., resolve_dynamic_variables=..., label=...,
  verbatim=...)` declares a port that needs these options. A `verbatim` input is taken
  as written in the node: no dynamic variable is resolved and no edge can enter it.
- `context.deactivate(port)` makes an output inactive
  ([control-flow.md](control-flow.md)).
- A generator sets `generator = True` and returns `GeneratorResult(outputs, patch)`.
- A node type that calls a model sets `consumes_tokens=True` and must declare a `usage`
  output of type `TokenUsage` ([tokens.md](tokens.md)). Registration fails otherwise.

## Ports of a node

A type with `declares_ports=True` lets each node add its own ports, under `ports` in the
graph file, written like the ports of a graph. Its inputs and outputs models must allow
extra fields. Declared names must be `snake_case` and differ from those of the type, and
an output cannot be a secret. Values are validated against the declared types, and every
declared output must get a value. Their types are part of the cook key.

## Color

A node may have a `color`, written `#rrggbb`, for editors. It has no effect on cooking.

## Identity

Every node, including graphs, has a `uid` that is unique everywhere. Uids are UUIDs,
and a node uses its parent's uid as its UUID namespace:

- A root graph has a random uid: `uuid4()`, stored in its JSON.
- Any other node has `uuid5(parent.uid, node.name)`. A generated node follows the same
  rule as any other.
- `for-each` and `agent-loop` pass their uid down. Each iteration has
  `uuid5(loop.uid, str(index))`, and the iteration's uid is the parent uid of the
  nodes inside it. The same child therefore has a different uid in every iteration
  and in every loop:

```text
for-each `loop`          L = uuid5(graph.uid, "loop")
  iteration 0            I = uuid5(L, "0")
    node `summarize`     uuid5(I, "summarize")
  iteration 1            J = uuid5(L, "1")
    node `summarize`     uuid5(J, "summarize")
```

As a result, the same graph used in two places gives different uids, and giving a
root graph a new uid changes the uid of everything inside it. Renaming or moving a
node changes its uid.

- Child uids are computed, never written in the graph JSON, so they cannot go stale.
  They appear in events, statuses and cook records, always next to `node_path`: the
  uid is for programs, the path for people.
- Wherever the API takes a node path, it also accepts a uid. Node names cannot
  contain `-`, so the two cannot be confused.
- A graph file without `uid` is valid; it gets one when loaded, written when saved.
- `graph.duplicate()` returns a deep copy with a new root uid.

## Ports and edges

- The port type is derived from the Pydantic annotation. JSON uses these names: `str`,
  `int`, `float`, `bool`, `any`, `secret`, `message`, `tool_spec`, `tool_call`,
  `tool_result`, `usage`, `inference_response`, `vector`, `list[...]`, `dict[...]`, and
  `namespace:type_name` for types registered by a library.
- A port has a technical name, used in edges, JSON and code, and a label, shown to
  people. Without a declared `label`, it is the name with spaces instead of underscores
  and a capital first letter: `max_steps` gives `Max steps`. Declare it with
  `port_field(label=...)`, `add_input(..., label=...)` or `label` in JSON. Labels need
  not be unique and are never used to find a port.
- Compatible means: same type; target is `any`; `int` to `float`; a subclass to its
  base; a member to a union that contains it; or `list[...]`/`dict[...]` whose
  contents are compatible. Anything else is rejected when connecting. An `any`
  source is accepted and checked at cook time.
- A `secret` can only go from the input of a nested graph to a `secret` input. A root
  graph has no secret inputs: its nodes name the variable themselves.
- Values are validated again at cook time on both sides.
- An input accepts one edge. A port declared `multiple=True` has a list type and
  accepts many edges; each edge supplies one element, in the order of `edges`.
- An edge connects siblings (output to input), a graph input to a child input, a
  child output to a graph output, or a graph input directly to a graph output. It
  never skips a level: cross levels through graph ports.
- Cycles are rejected when connecting.

## Messages

A `Message` has `role`, `content` (text in 0.1), `tool_calls`, `tool_call_id`,
`reasoning_details`, `source_path`, `category`, `tokens` and `context_tokens`.

`reasoning_details` is what the provider returned, kept exactly as received and sent
back unchanged with that message. Some models need it to continue after a tool call.
Never edit, reorder or summarize it; compaction drops it only together with its
message.

## Categories

Every node type has a default `category`, and a node may override it. Constants:
`generic`, `instruction`, `context`, `tool-result`, `reasoning`, `summary`,
`control`. Libraries may use other lowercase names.

Each `Message` carries `source_path` and `category`. When a node turns input text
into a message, the message takes them from the node connected to that input. This
is how compaction selects only some nodes ([tokens.md](tokens.md#compaction)).
