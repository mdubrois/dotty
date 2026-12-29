"""The modules of the web page that need no browser."""

# system imports
import json
import os
import shutil
import subprocess
from pathlib import Path

# third-party imports
import pytest

# local imports
from dotty.adapters.inbound.http import WEB_FOLDER

OLDEST_NODE = 15  # The first with "??=", which the page uses.


def find_node():
    """Return a Node.js that can read the page's modules, or None.

    nvm is often loaded only by interactive shells, so its versions may be missing
    from ``PATH`` or hidden there by an older one.
    """
    nvm = Path(os.environ.get("NVM_DIR") or Path.home() / ".nvm")
    installed = sorted(nvm.glob("versions/node/*/bin/node"))
    for path in filter(None, [shutil.which("node"), *map(str, installed)]):
        done = subprocess.run(  # noqa: S603
            [path, "--version"], capture_output=True, text=True, timeout=30
        )
        major = done.stdout.strip().removeprefix("v").split(".")[0]
        if done.returncode == 0 and major.isdigit() and int(major) >= OLDEST_NODE:
            return path
    return None


NODE = find_node()
OUTPUTS = """
import { Run } from "./run.js";

const run = new Run("id", {}, () => {});
for (const name of ["a", "b"]) {
  run.nodes.set(`inner/${name}`, { path: `inner/${name}`, cook_id: name });
  run.records.set(name, { outputs: { text: name } });
}
const nodes = ["a", "b"].map((name) => ({ name, type: "builtin:text-node" }));
const edge = (source, port) => ({ source, target: `graph.outputs.${port}` });
const body = {
  outputs: { all: { multiple: true }, one: {}, partly: { multiple: true } },
  nodes,
  edges: [
    edge("a.outputs.text", "all"),
    edge("b.outputs.text", "all"),
    edge("b.outputs.text", "one"),
    edge("a.outputs.text", "partly"),
    edge("graph.inputs.text", "partly"),
  ],
};
console.log(JSON.stringify(run.body_outputs(body, "inner")));
"""


CONTINUING = """
import { Run } from "./run.js";

const sent = [];
const nodes = [
  { node_path: "a", status: "cooked", cook_id: "1" },
  { node_path: "loop/0/x", status: "dirty" },
  { node_path: "failed", status: "dirty" },
  { node_path: "far", status: "cooked", cook_id: "2" },
];
globalThis.fetch = async (path, options) => {
  if (options) sent.push(JSON.parse(options.body));
  const started = { run_id: "r", cook_uid: "c" };
  return { ok: true, json: async () => (options ? started : nodes) };
};
const names = (run) => [...run.nodes.keys()];
const settings = { graph: { name: "g" }, inputs: {} };
const first = await Run.start(settings);
for (const path of ["a", "loop/0/x", "loop/1/x"]) first.node(path).status = "cooked";
first.node("failed").status = "failed";
first.records.set("1", { outputs: {} });
const whole = await Run.start(settings, { cook_uid: "c", previous: first });
const one = await Run.start(settings, { target: "a", cook_uid: "c", previous: first });
const other = await Run.start(settings, { target: "a", previous: first });
one.on_change = () => {};
const before = names(one);
await one.settle();
console.log(JSON.stringify({
  sent: sent.map(({ cook, recook, target }) => [cook ?? null, recook ?? null, target]),
  graphs: sent.every((body) => body.graph.name === "g"),
  whole: [names(whole), whole.records.size, whole.partial],
  other: names(other),
  before,
  after: names(one),
}));
"""

FAILURES = """
import { Run } from "./run.js";

const run = new Run("id", {}, () => {});
const fail = (path, more) =>
  Object.assign(run.node(path), { status: "failed", ...more });
fail("loop", { error: "loop: failed in loop/0/ask" });
fail("loop/0", {});
fail("loop/0/ask", { error: "no key", traceback: "Traceback" });
run.node("loop/0/ask").logs.push({ level: "info", message: "asking" });
fail("looped", { error: "other" });
const paths = ["loop", "loop/0/ask", "looped"];
console.log(JSON.stringify(paths.map((path) => run.failure_text(path))));
"""

COLORS = r"""
import { log_tokens, python_tokens } from "./highlight.js";

const code = `@cached
def print(x):  # say
    return f"é {x}" + 'a\\'b' + str(0x1F) if x.str else None
\"\"\"doc
def\"\"\" + "open`;
const log = `code: ValueError: no

info: Traceback (most recent call last):
info:   File "/a b.py", line 2, in run
info:     return 1
info:            ^
info: ValueError: no
def is not code here`;
const kinds = (tokens) =>
  tokens.filter(([kind]) => kind).map((token) => token.join(" "));
const text = (tokens) => tokens.map(([, part]) => part).join("");
console.log(JSON.stringify({
  same: text(python_tokens(code)) === code && text(log_tokens(log)) === log,
  code: kinds(python_tokens(code)),
  log: kinds(log_tokens(log)).filter((item) => item !== "level_info info"),
}));
"""


TABS = """
import { document_now, hold, new_document, settled, state } from "./state.js";

const seen = [];
let finish = null;
const waiting = new Promise((resolve) => (finish = resolve));
const change = async () => {
  await hold(waiting);
  // What follows a change may start another one.
  await hold(Promise.reject(new Error("refused")).finally(() => seen.push("change")));
};
const changing = change().catch((error) => seen.push(error.message));
const leaving = settled().then(() => seen.push("left"));
finish();
await Promise.all([changing, leaving]);

Object.assign(state, { cook_uid: "a", copied: "node" });
state.places.set("", "moved");
const first = document_now();
Object.assign(state, new_document());
const second = [state.cook_uid, state.places.size, state.copied];
Object.assign(state, first);
const back = [state.cook_uid, state.places.size, "copied" in first];
console.log(JSON.stringify({ seen, second, back }));
"""


def run_script(tmp_path, script):
    """Return what a script prints, next to the modules of the page."""
    folder = tmp_path / "web"
    shutil.copytree(WEB_FOLDER, folder)
    (folder / "package.json").write_text('{"type": "module"}')
    (folder / "check.js").write_text(script)
    done = subprocess.run(  # noqa: S603
        [NODE, "check.js"], cwd=folder, capture_output=True, text=True, timeout=30
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


@pytest.mark.skipif(NODE is None, reason=f"needs Node.js {OLDEST_NODE} or newer")
def test_outputs_of_a_nested_graph(tmp_path):
    # "partly" also takes an input of the graph, which the page does not know.
    assert run_script(tmp_path, OUTPUTS) == {"all": ["a", "b"], "one": "b"}


@pytest.mark.skipif(NODE is None, reason=f"needs Node.js {OLDEST_NODE} or newer")
def test_continuing_a_cook(tmp_path):
    found = run_script(tmp_path, CONTINUING)
    assert found["graphs"], "the graph may have changed, so it is always sent"
    assert found["sent"] == [
        [None, None, None],
        ["c", None, None],
        ["c", ["a"], "a"],
        [None, None, "a"],
    ]
    assert found["whole"] == [[], 1, False]
    assert found["other"] == [], "cook graphs share nothing"
    assert found["before"] == ["a", "loop/0/x", "loop/1/x", "failed"]
    assert found["after"] == ["a", "loop/1/x", "failed", "far"]


@pytest.mark.skipif(NODE is None, reason=f"needs Node.js {OLDEST_NODE} or newer")
def test_log_of_a_failure(tmp_path):
    inner = "no key\n\ninfo: asking\n\nTraceback"
    assert run_script(tmp_path, FAILURES) == [inner, inner, "other"]


@pytest.mark.skipif(NODE is None, reason=f"needs Node.js {OLDEST_NODE} or newer")
def test_colors_of_python_and_logs(tmp_path):
    found = run_script(tmp_path, COLORS)
    assert found["same"], "coloring must not change the text"
    assert found["code"] == [
        "decorator @cached",
        "keyword def",
        "name print",
        "comment # say",
        "keyword return",
        'string f"é {x}"',
        "string 'a\\'b'",
        "builtin str",
        "number 0x1F",
        "keyword if",
        "keyword else",
        "constant None",
        'string """doc\ndef"""',
        'string "open',
    ]
    assert found["log"] == [
        "trace Traceback (most recent call last):",
        'string "/a b.py"',
        "number 2",
        "name run",
        "keyword return",
        "number 1",
        "mark            ^",
        "error ValueError",
    ]


@pytest.mark.skipif(NODE is None, reason=f"needs Node.js {OLDEST_NODE} or newer")
def test_changing_tab_waits_for_changes(tmp_path):
    found = run_script(tmp_path, TABS)
    assert found["seen"] == ["change", "refused", "left"]
    assert found["second"] == [None, 0, "node"], "only the copied node is shared"
    assert found["back"] == ["a", 1, False]
