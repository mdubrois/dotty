# Dotty by example

This guide explains Dotty with ten small graphs, from the simplest to an agent that uses
tools. Each one is a file in [examples/graphs](https://github.com/mdubrois/dotty/tree/main/examples/graphs), shown as the web page
shows it after cooking.

If you are a program, or want the exact JSON and Python rules, read
[agent.md](agent.md).

## The idea

| Word | Meaning |
| --- | --- |
| **Node** | One step: join texts, ask a model, call a tool |
| **Port** | An input or an output of a node. Each has a type, such as `str` |
| **Edge** | A line that carries a value from an output to an input |
| **Graph** | Nodes and edges. It has inputs and outputs too, so it can be a node of another graph |
| **Cook** | Do the work of a node, or of a whole graph |

A node cooks as soon as all its inputs are ready. Nodes that do not wait for each other
cook at the same time. You never write the order: the edges give it.

## Try the examples

```bash
uv sync --all-extras
uv run dotty cook examples/graphs/hello.json --input name=Ada
```

To see and change them in the browser, start the page, open http://127.0.0.1:8000 and drop
a file on it:

```bash
DOTTY_ALLOW_INLINE_GRAPHS=1 DOTTY_GRAPHS_DIR=examples/graphs \
  uv run --env-file .env uvicorn --factory dotty.adapters.inbound.http:create_app
```

`.env` holds your OpenRouter key ([README](https://github.com/mdubrois/dotty/blob/main/README.md#try-it)). Without one, remove
`--env-file .env`: the examples that call no model still cook. Start commands from the
root of the repository.

| Example | Shows | Calls a model |
| --- | --- | --- |
| [hello](#hello) | Nodes, edges, inputs and outputs | No |
| [branches](#branches) | Choosing a path | No |
| [for-each](#for-each) | Repeating work for each item of a list | No |
| [nested](#nested) | A graph inside a graph | No |
| [capital](#capital) | Asking a model | Yes |
| [explainer](#explainer) | Building a prompt, and options | Yes |
| [compare](#compare) | Several model calls at once | Yes |
| [tools](#tools) | An agent that calls tools | Yes |
| [discussion](#discussion) | A conversation in several turns | Yes |
| [agent-loop](#agent-loop) | Measuring the context of an agent | Yes |

In the images, the answers of models are written in advance, so yours will differ, and so
will the times and the token counts.

## Without a model

### hello

![The hello graph: a greeting and a name enter a merge node](images/hello.png)

Read it from left to right. The dashed boxes are the inputs and outputs of the graph.
`greeting` holds the text *Hello*. `merge` waits for both texts, joins them with a space
and gives the result to the graph output.

*Texts* accepts several edges. They are joined in the order in which they were connected,
not in the order in which they are drawn.

```bash
uv run dotty cook examples/graphs/hello.json --input name=Ada
```

### branches

![The branches graph: shout is cooked and whisper is skipped](images/branches.png)

`is_question` looks for a `?` and sends the text to one side only. The other side is
**skipped**, which is not an error. `rejoin` takes what arrives and ignores the skipped
branch. `shout` and `whisper` are *python-code* nodes: a few lines of Python written in the
graph.

```bash
uv run dotty cook examples/graphs/branches.json --input text="Is it raining?"
```

Try it with a text that has no question mark.

### for-each

![The for-each graph: a list of words enters a loop, then a report](images/for-each.png)

`each_word` contains a small graph, its *body*, and cooks it once per word, in parallel. The
results come back as a list, in the order of the words. Double-click the node to see inside.

```bash
uv run dotty cook examples/graphs/for-each.json --input 'words=["graph", "node", "edge"]'
```

### nested

![The nested graph: a tidy graph, then the graph of hello.json](images/nested.png)

Both nodes are graphs. `tidy` is written in this file. `hello` is the first example, read
from its own file, so a graph can be reused without copying it. Double-click either one to
open it, and press U to come back.

```bash
uv run dotty cook examples/graphs/nested.json --input name="  ada   lovelace "
```

## With a model

These need `OPENROUTER_API_KEY`, and each cook is billed by OpenRouter.

### capital

![The capital graph: a system prompt and a user prompt enter an inference node](images/capital.png)

The smallest useful AI graph. *inference* asks a model once: *System* says how to behave,
and *Prompt* is the question.

```bash
uv run --env-file .env dotty cook examples/graphs/capital.json
```

### explainer

![The explainer graph: an instruction and a topic are merged into a prompt](images/explainer.png)

The prompt is made of a fixed instruction and the topic you give. The instruction contains
`${CONTEXT_OPTIONS.language}`, replaced when the node cooks. Such **context options** change
a graph without editing it:

```bash
uv run --env-file .env dotty cook examples/graphs/explainer.json \
  --input topic=tides --context-option language=French
```

### compare

![The compare graph: a loop explains each topic, then a model compares them](images/compare.png)

`each_topic` asks the model about every topic at the same time, `notes` joins the answers,
and `compare` reads them all. Use this shape to split a large job, then sum it up.

```bash
uv run --env-file .env dotty cook examples/graphs/compare.json \
  --input 'topics=["tides", "waves"]'
```

### tools

![The tools graph: a list of weather tools and a question enter an agent](images/tools.png)

`weather_tools` starts [a small MCP server](https://github.com/mdubrois/dotty/blob/main/examples/tools/weather_server.py) and lists
its tools. `agent` is an *agent-loop*: the model asks for tools, Dotty calls them and sends
back the results, until the model answers. *Steps* says how many times the model was asked.
The weather is invented.

```bash
uv run --env-file .env dotty cook examples/graphs/tools.json \
  --input question="Is it warmer in Lisbon or in Oslo?"
```

### discussion

![The discussion graph: the messages of turn 1 enter turn 2](images/discussion.png)

A discussion is a chain of *agent-loop* nodes. The *Messages* of `turn_1` go to `turn_2`, so
the model knows what *it* means in the second question.

```bash
uv run --env-file .env dotty cook examples/graphs/discussion.json \
  --input question="What is the capital of France?" \
  --input follow_up="Which river crosses it?"
```

### agent-loop

![The agent-loop graph: an agent, then a node that measures its context](images/agent-loop.png)

One text node names the model for two nodes. `context_usage` measures how much of the
model's memory, its context window, the conversation fills. The system prompt is
unfinished: write your own in `system_prompt`.

```bash
uv run --env-file .env dotty cook examples/graphs/agent-loop.json \
  --input user_prompt="Say hello."
```

## What happens when you cook

Your file is never changed. Dotty copies it to `./.dotty/cooks` and stores every result
next to the copy.

- **Cook your file again** (**Run**): a new copy, where everything cooks again.
- **Cook the copy** (**Continue**): only what is new, changed or failed cooks. The rest comes
  from the cache, and no model is asked twice.

If a node fails, the nodes after it are skipped and the others go on. Fix the problem, then
continue: what succeeded is kept. Cooks contain your prompts and answers, so treat that
folder as private.

## Next

- Use the web page: [README](https://github.com/mdubrois/dotty/blob/main/README.md#web-page)
- Write graphs in Python or JSON: [agent.md](agent.md)
- Write your own node types: [libraries.md](spec/libraries.md), with
  [an example](https://github.com/mdubrois/dotty/tree/main/examples/libraries/text_tools)

To make the images again after changing an example or the page:

```bash
uv run python tools/capture_examples.py          # all of them; needs Chrome, no API key
uv run python tools/capture_examples.py hello    # one
```
