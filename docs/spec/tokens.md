# Token usage and context size

Two different measures. Never use one in place of the other:

- **Usage** is what was consumed, and only grows: cost and reporting.
- **Context size** is how much the current messages fill the model's window. It is
  what decides compaction, and it shrinks after compaction.

## Usage

`TokenUsage` has `input_tokens`, `output_tokens`, `cached_input_tokens`,
`reasoning_tokens`, `cost`, `model` and `estimated`. The first two are mandatory.
Cached and reasoning tokens are already included in them; do not add them again.

- Use the numbers the provider reports (`prompt_tokens`, `completion_tokens`). If
  they are missing, for example after an interrupted stream, estimate them with
  `token_counter` and set `estimated=true`. Never report zero for an unknown value.
- `embed-text` has `output_tokens=0`. `compact-context` reports its own model call.
- Retries that consumed tokens are added to the node's usage. A failed node keeps the
  usage it had.
- Usage is in the cook record, the node's status and `node_finished`. Containers
  report the sum of their children.
- `run.usage()` and `run.usage(path)` work at any time during a run. They return
  `spent` (cooked in this run) and `from_cache` (consumed by an earlier
  run) separately, each in total, per model and per category.
- Hooks can read `context.usage`. `cook` cannot: the total depends on what cooked
  first in parallel, so using it would make cached results wrong. A decision inside
  the graph uses values received through edges.

## Context size

- Every message has an estimated `tokens`. A model's reply also has `context_tokens`:
  the reported `input_tokens + output_tokens` of that call.
- The size of a list of messages is the latest `context_tokens`, plus the estimates of
  the messages after it. Without one, it is the sum of the estimates.
- `compact-context` removes `context_tokens` from what it returns, because they no
  longer describe the list.
- `ratio` is the size divided by `window`, which defaults to the model's context window
  as reported by the provider. If it is unknown and `window` is not set,
  `context-usage` and `compact-context` fail and say so.
- `by_category` gives the estimated tokens per category, to choose what to compact.

`context-usage` can be placed anywhere messages flow. To decide explicitly:

```text
answer.outputs.messages  > measure.inputs.messages     builtin:context-usage
measure.outputs.ratio    > is_full.inputs.value        builtin:condition
                                                       greater_than 0.8
```

## Compaction

`compact-context` returns `messages` unchanged, with zero usage, when their size plus
`extra_tokens` is at most `compact_at` of the window. Otherwise it reduces them to
`compact_to`. The gap between the two matters: compacting to just under the trigger
would compact again at every step, and each compaction also loses the provider's prompt
cache.

1. Never touch system messages, the last `keep_last` messages, or messages outside
   `categories`. The default is every category except `instruction`.
2. Replace the oldest remaining messages by one summary message of category `summary`,
   until the target is reached. `truncate` drops them instead.
3. If the target is not reached, shorten the longest tool results among the last
   `keep_last`, marking where text was removed.
4. The target is a goal, the trigger is a limit: a result between the two is accepted
   with a warning. A result still above `compact_at` raises `ContextOverflowError`,
   giving the tokens per category.

Never separate a tool call from its results. If the messages to summarize do not fit in
the summarizing model's window, summarize them in chunks. Order is preserved.

## Auto-compaction

`inference` declares one default pre hook, `dotty.builtin.hooks:auto_compact`:

1. Get the model's window from the `window` input, else from the provider (OpenRouter
   lists it for every model). If it is unknown, log a warning and continue.
2. Measure everything that will be sent: system, history, prompt and tool schemas.
3. The limit is `compact_at` (80%) of the window, or `window - max_tokens` when
   `max_tokens` is set and that is lower. At or under the limit, do nothing.
4. Otherwise insert a `compact-context` node before the inference, on its `messages`
   edge, named `<node>_compact`. Its `compact_at` is that limit as a ratio, its
   `compact_to` is 40% or the limit if lower, and its `extra_tokens` is the size of
   everything except the history. The inference then waits for it.

The compaction is an ordinary node: visible in the graph, with its own status, timing,
usage and cook record. In an `agent-loop` it appears inside the iteration that needed
it.

- If `messages` is not connected, or the rest alone is too big, there is nothing to
  compact: send the request if it fits in the window, else raise
  `ContextOverflowError` without calling the model.
- The inserted node does not trigger another compaction of the same inference.
- `auto_compact=false` disables the hook for a node.
