# Command line, Python and HTTP

## Command line

```bash
dotty cook --scheduler in-process /library/graph-task-A.json
```

Cooks every node in one process. Given a cook file, the same command resumes it.

| Option | Meaning |
| --- | --- |
| `--scheduler NAME` | `in-process`, `out-of-process` or `distributed`, for every node |
| `--cook-folder PATH` | Where to write the cook graph and its data |
| `--input NAME=VALUE` | A graph input; repeatable |
| `--context-option NAME=VALUE` | A context option; repeatable |
| `--max-parallel N` | Leaf nodes cooking at once; default 4 |
| `--target NODE`, `--from-node NODE` | Cook part of the graph |
| `--recook NODE` | Ignore the cached result; repeatable |
| `--recook-downstream` | Also recook everything after the recooked nodes |
| `--fail-fast` | Stop at the first failure |
| `--data-collection allow\|deny`, `--zdr` | See [Privacy of a run](#privacy-of-a-run) |
| `--json` | Write events to stdout as one JSON object per line |

- Input values are converted to the port's type: text for `str`, JSON otherwise.
- Progress, logs and the cook file's path go to stderr. Outputs go to stdout as JSON;
  with `--json` they are in the last event.
- Exit codes: 0 cooked, 1 a node failed, 2 invalid graph or arguments, 130 cancelled
  with Ctrl+C.
- Declare the `dotty` command in `[project.scripts]`. Use `argparse`.
- The CLI only parses arguments and calls the same `run_service` as Python and HTTP;
  it contains no logic of its own.

## Python

`run.status()` returns the run and all nodes; `run.status(path)` returns one;
`run.usage()` returns token totals; `run.graph` is the graph with generated nodes;
`run.events()`, `run.result()` and `run.cancel()` do what they say.

A finished run is released: only the caller keeps it, and with it its outputs.
`RunService.keep_finished` keeps the last ones, so that `get` can return them. HTTP
keeps 100. `find` also reads finished runs from the cook folder, so HTTP shows older ones,
even after a restart, with the cook graph as it is now. A run that was interrupted before
its end is not stored: its cook graph is, and resuming it reuses what was cooked.

`Engine` takes, besides the libraries:

| Argument | Meaning |
| --- | --- |
| `store` | `sqlite` (default), `filesystem`, or a `PostgresStore` |
| `environment` | An object with `get(name) -> str \| None` that replaces `os.environ` for this engine: `ENV_VAR` dynamic variables, inherited variables and `DOTTY_*` settings |
| `inference` | Model providers by name, for example `{"openrouter": fake}` in tests |

- `result.cook_uid` identifies the cook graph, with every store. `result.cook_path` is its
  file, or `None` in Postgres. `cook`, `start` and `open` take either.
- `engine.open(cook, cipher=..., owner=...)` returns the cook graph.
- `owner`, `engine.delete_cook(cook, owner=...)` and `engine.delete_cooks(owner=...)` need
  the [Postgres store](storage-and-events.md#postgres).

## Privacy of a run

`data_collection="deny"` and `zdr=True`, given to `start`, `cook` or `prepare`, apply to
every request that the run sends to a model, including those of hooks, generated nodes
and third-party nodes that use `context.services`. For each request the strictest of the
run and the node wins, so a node can add a rule but not remove one.

- They are stored in the `cook` object, so resuming keeps them. Giving them again
  replaces them.
- They are not part of the cook key of the nodes: a cached result sends nothing.
- They do not cover tools, web searches, or code that calls a service by itself.

## HTTP

In `adapters/inbound/http.py`, calling the same `run_service`:

| Request | Purpose |
| --- | --- |
| `GET /` | The [web page](#web-page) |
| `GET /version` | The `version` of Dotty, shown next to its name on the page |
| `GET /node-types` | Registered types with their port schemas, whether each is the `latest` version, and whether its nodes need a `body` |
| `POST /graphs/check` | Describe a `graph`, even unfinished, without cooking it: its conformed description, its `problems`, its `refused_edges`, the `ports` of every node by path, in `files` the graphs read from other files, and in `needed_inputs` the inputs that must have a value, by the path of their graph |
| `POST /graphs/locate` | The `path` of a graph file, and its `name` from the graphs folder, from its `name` and exact `text`; or null |
| `GET /cooks` | The 50 newest cook graphs of the cook folder: `cook_uid`, `name`, `file` and its full `path`, `created_at`, and the `run_id`, `started_at` and `status` of the last run, or null |
| `GET /cooks/{cook_uid}` | One of them |
| `GET /cooks/{cook_uid}/graph` | Its graph, including generated nodes |
| `POST /runs` | Start a run: `graph`, `cook` (the `cook_uid` to resume) or both, `inputs`, `context_options`, `scheduler`, `max_parallel`, `target`, `from_node`, `recook`, `recook_downstream`, `data_collection`, `zdr`. Returns 202, `run_id` and `cook_uid`, the root uid of the cook graph |
| `GET /runs/{run_id}` | Run status, timing and outputs |
| `GET /runs/{run_id}/nodes` | Status of every node |
| `GET /runs/{run_id}/nodes/{node:path}` | Status of one node, by path or uid |
| `GET /runs/{run_id}/usage` | Token usage, total, per model and per category |
| `GET /runs/{run_id}/graph` | The graph including generated nodes |
| `GET /runs/{run_id}/events` | Server-sent events; `id` is `seq`, honoring `Last-Event-ID` |
| `POST /runs/{run_id}/cancel` | Cancel |
| `GET /runs/{run_id}/artifacts/{cook_id}` | One cook record |
| `GET /runs/{run_id}/messages/{digest}` | One message that a record refers to, by a digest of its `items` |

- `graph` names a file in the folder given by `DOTTY_GRAPHS_DIR`. Graphs sent
  inline are refused unless `DOTTY_ALLOW_INLINE_GRAPHS=1`, because a graph can
  run arbitrary programs. Reject names that leave the folder.
- With both `graph` and `cook`, the graph replaces the design of that cook graph, which
  [goes on](cooking.md#design-graphs-and-cook-graphs) from its results. `inputs`,
  `context_options` and `scheduler`, if given, then replace all the stored ones.
- `GET /cooks` also needs `DOTTY_ALLOW_INLINE_GRAPHS=1`: other requests need a uid that
  the caller already knows, and this one shows everything that was cooked. Encrypted cook
  graphs are not listed.
- `POST /graphs/locate` looks in `DOTTY_GRAPHS_DIR`, or in the working folder, but
  not in hidden folders. It answers null unless exactly one file matches, so it tells
  nothing of a file to a caller that does not have it already.
- With an inline `graph`, `graph_path` is where its file is, if it has one: the paths of
  `graph-file` nodes start there. These files are only read for inline graphs, in
  `POST /runs` and `POST /graphs/check`, if `DOTTY_ALLOW_INLINE_GRAPHS=1`. The relative
  `working_dir` and interpreters of the graph start there too.
- The cook folder comes from the server's configuration, never from a request.
- Refuse with 403 a request whose `Host` is not `localhost`, `127.0.0.1`, `[::1]` or a
  name in `DOTTY_ALLOWED_HOSTS`, separated by commas: a web site can point its own name
  at this computer. Refuse also a request other than a GET whose `Origin` is another
  site.
- Bind to `127.0.0.1` by default. There is no authentication; say so in the
  README.

## Web page

`GET /` makes, shows and cooks graphs. Its files are in `adapters/inbound/web/`, served
under `/web`: plain HTML, CSS and JavaScript modules, with no build step, no dependency
and nothing loaded from another site. The page uses only the API above.

**Tabs**

- New, Open, a dropped file and **Past cooks** each open a graph in a new tab, under the
  header. A click on a tab shows its graph; its cross, or a middle click, closes it.
- Each tab has its own design, file, undo, settings, level, zoom, selection, run and
  message. The copied node and the panels are shared.
- A run goes on while another tab is on the screen, and a dot on its tab shows its
  status. At most 4 tabs cook at once, because a browser limits its connections to a
  server, and each run that is followed takes one.
- The page changes tab once the work on the graph on the screen is done, such as a
  change that the server checks: that work never reaches the graph of another tab.
- A file that is already open, and did not change since, shows its tab instead of a
  second one. So does a cook graph, which two tabs must not continue.
- Closing a tab asks first if it has unsaved changes, marked `*`, and is refused while
  its run cooks. Without a tab, the page is as it was at first.

**Cooking**

- The graph is sent inline to `POST /runs`, so the server needs
  `DOTTY_ALLOW_INLINE_GRAPHS=1`.
- **Run** makes a new cook graph, where everything cooks. **Continue** sends the design as
  it is now to the cook graph on the screen: nodes that are new or changed cook, and the
  others keep their results. It is shown once there is a cook graph, and stays after
  a change, an undo or a reload.
- **Past cooks** lists the cook graphs of the server. Choosing one shows its graph, with the
  status and results of its last run, ready to continue. Opening a cook file does the same
  if the server has its data; otherwise it is opened as a new design graph.
- Inputs, context options, scheduler and `max_parallel` are arguments of the run.
  Interpreters, `env` and `inherit_env` replace those of the graph's `execution`. The
  settings of a node still win over them.
- Each node shows its status, time and result, from the events and the cook records. The
  outputs of `builtin:graph` and `builtin:for-each`, which have no cook record, are read
  from the nodes inside them.
- The details of a node list all its outputs, before and after it cooked. Messages are
  read by digest and shown as a conversation, with its reasoning and tool calls.
- A failed node shows its error, then a **Log** to open: the error, the logs and the
  traceback of the node, or of the nodes inside it that failed, with a button to copy it.
- The name of the cook file is shown above the graph, with a button to copy its full path.
- The panel of a node shows its name, inputs, outputs, the button to delete it, then
  facts about it.
- The play button of a node, or a right click on it, cooks it alone, with `target`.
  It continues the cook graph on the screen, if there is one: the nodes before it that did
  not change come from the cache, and the node itself is named in `recook` if it had cooked
  or failed. Nodes after it lose their result on the screen, until the end of the run
  tells which are still right.
- `#<run_id>` in the address is the run of the tab on the screen. Opening that address
  shows the run again, while its cook graph is in the cook folder.
- Reloading the page shows its tabs again. Each has its unsaved changes, its file, what is
  written in the settings, the level that was open and the results of the last run, which
  are only read when the tab is shown. Undo starts anew. `env` values with a secret name
  are not kept. Closing the page forgets everything.

**Designing**

- The page changes the design graph, never the cook graph or its generated nodes, and
  nothing while a run of that graph is cooking.
- `POST /graphs/check` says which ports a node has, which edges are allowed and what is
  wrong. The page repeats none of these rules, except names and circles, which it
  refuses at once. An edge that the server refuses is not added; other problems are
  listed, and the graph can still be saved.
- The name typed for a node or a graph port is corrected to the nearest valid one:
  `snake_case`, starting with a letter, not reserved, and with a number if it is already
  used. Labels are kept as typed.
- A copied node is pasted with its inputs, settings and body, under a free name and
  without its edges, at any level of any graph opened in the same page. It never goes
  to the clipboard of the computer.
- The graph of a `graph-file` node can be opened inside it, but not changed there. It is
  read again at each change and before each run, and is not saved with the design.
- Each node has a color, from its place until one is chosen. New nodes get the color
  that the fewest nodes have.
- Shift and click, or Shift and drag around them, selects several nodes, which move
  together. Ctrl or Command and G groups them; with Shift too, it ungroups. A group has a
  name, a description and a color, and dragging it moves its nodes. Deleting a group
  keeps its nodes.
- A picture button, at the bottom right, downloads the whole level on the screen as a
  PNG named after the graph with the local time, as `explainer-2026-01-31-14-05-09.png`.
- The edge of each side panel is dragged, or moved with the arrow keys, to resize it, and a
  double click resets it. The browser keeps the widths, for every graph.
- Python code, logs and tracebacks are colored.
- The key `A` shows the whole level, and `F` the selected node.
- Ctrl and B collapses or opens the panel on the left, and Ctrl and A the one on the right,
  as their buttons do. In a field, they keep their usual meaning.
- Positions are saved in the graph. Those of a level are written when a card is moved or
  its graph changes; a level without them is laid out automatically.
- New, Open, Save, Save +1, Stop and Run are icons, named by their tooltips. The panels
  on the left and on the right each have a button to collapse them.
- The **?** icon opens the documentation site, https://mdubrois.github.io/dotty/, in a new
  tab of the browser. The page itself loads nothing from it.
- A node with its own ports has fields to add, rename, type and remove them.
- Moving a card, or changing a color or a group, keeps every result, and the cook graph. Changing anything
  else of a node forgets its result and those after it on the screen.
- The browser saves the file: the server never writes a design graph. Saving writes in
  the file that was opened or saved before, whatever the name of the graph, and asks
  first if another program changed it. It asks for a place when there is none: for a new
  graph, a run shown again, or a cook file, which is never replaced. A browser that
  cannot write files downloads a copy.
- **Save +1** writes a new file next to the one that was opened, and goes on with it:
  `g.json`, `g.v001.json`, `g.v002.json`. The number follows the highest in the folder, so
  no version is replaced, and the name of the graph stays. The browser asks for the
  folder the first time.
- The header shows the path of the file, found by the server, or its name. The file holds the context options, interpreters and environment of the
  form, but not the inputs. A graph saved under another
  file name takes that name.
- Ports are shown by their label, with their technical name next to it.

**Safety**

- The page refuses `env` names that look like secrets, and any value but an `ENV_VAR`
  dynamic variable in a `secret` port, because graph and cook files contain them.
- Values are always inserted as text, never as HTML.
