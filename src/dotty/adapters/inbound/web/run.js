/** Starts a run and follows it: status, time and results of every node. */

import { names_of } from "./edits.js";
import { follow } from "./layout.js";

const FOR_EACH = "builtin:for-each";
const AGENT_LOOP = "builtin:agent-loop";
export const MAX_ITEMS = 20;

/** Call the server, and return its answer or throw what it says. */
export async function request(path, options) {
  const answer = await fetch(path, options);
  const data = await answer.json().catch(() => null);
  if (answer.ok) return data;
  // This is the answer for an address that does not exist, not for a lost run.
  if (answer.status === 404 && data?.detail === "Not Found") {
    throw new Error("the server is older than this page. Restart the server, then reload the page.");
  }
  const detail = data?.detail ?? `The server answered ${answer.status}.`;
  throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail, null, 2));
}

/** Send a JSON body to the server, and return its answer. */
export function post(path, body) {
  return request(path, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
}

/** One run on the server, and what is known of it here. */
export class Run {
  /** `on_change` is called with "status" or "graph" when something changed. */
  constructor(run_id, inputs, on_change) {
    this.run_id = run_id;
    this.inputs = inputs;
    this.on_change = on_change;
    this.status = "cooking";
    this.error = null;
    this.outputs = {};
    this.usage = null;
    this.nodes = new Map();
    this.records = new Map();
    this.messages = new Map();
    this.started = performance.now();
    this.elapsed_ms = null;
    this.source = null;
    /** Whether the events leave out nodes that have a result from another run. */
    this.partial = false;
  }

  /**
   * Start cooking a graph, or only the node at `target` and what it needs.
   *
   * With `cook_uid`, the graph takes the place of the one of that cook graph: only
   * the nodes that are new or changed cook. `previous` is the run on the screen.
   */
  static async start(settings, { target = null, cook_uid = null, previous = null } = {}) {
    const body = { ...settings, target, ...(cook_uid ? { cook: cook_uid } : {}) };
    const same = cook_uid !== null && previous?.cook_uid === cook_uid;
    const done = same && ["cooked", "failed"].includes(previous.nodes.get(target)?.status);
    if (done) body.recook = [target];
    const started = await post("runs", body);
    const run = new Run(started.run_id, body.inputs, null);
    Object.assign(run, { cook_uid: started.cook_uid, target, partial: target !== null });
    if (same) {
      // A record never changes. A whole run tells again the status of every node.
      if (target) run.nodes = new Map(previous.nodes);
      run.messages = new Map([...previous.messages].filter(([, message]) => message));
      run.records = new Map([...previous.records].filter(([, record]) => record));
    }
    return run;
  }

  /** Return a run that the server has, with its graph. */
  static async open(run_id) {
    const run = new Run(encodeURIComponent(run_id), {}, null);
    const graph = await run.graph();
    // Its events do not tell the nodes that it did not need.
    Object.assign(run, { cook_uid: graph.uid, inputs: graph.cook?.inputs ?? {}, partial: true });
    return { run, graph };
  }

  get cooking() {
    return this.status === "cooking";
  }

  /** Return the graph as the server has it, with its generated nodes. */
  graph() {
    return request(`runs/${this.run_id}/graph`);
  }

  cancel() {
    return request(`runs/${this.run_id}/cancel`, { method: "POST" });
  }

  /** Read every event from the first, then the new ones. */
  listen() {
    this.source = new EventSource(`runs/${this.run_id}/events`);
    const types = ["run_started", "node_queued", "node_started", "node_log",
      "node_chunk", "nodes_added", "node_finished", "run_finished"];
    for (const type of types) {
      this.source.addEventListener(type, (message) => this.receive(JSON.parse(message.data)));
    }
    this.source.addEventListener("error", () => {
      if (this.source.readyState !== EventSource.CLOSED || !this.cooking) return;
      this.status = "unknown";
      this.error = "The connection to the server is lost, or it no longer has this run.";
      this.elapsed_ms = performance.now() - this.started;
      this.on_change("status");
    });
  }

  /** Stop listening. The run itself continues. */
  close() {
    this.source?.close();
  }

  node(path) {
    if (!this.nodes.has(path)) this.nodes.set(path, { path, status: "idle", logs: [], chunks: {} });
    return this.nodes.get(path);
  }

  /** Forget what is known of a node, since it is no longer the one that cooked. */
  forget(names, { inside = true } = {}) {
    for (const path of [...this.nodes.keys()]) {
      const own = names_of(path);
      if (!inside && own.length !== names.length) continue;
      if (names.every((name, index) => own[index] === name)) this.nodes.delete(path);
    }
  }

  receive(event) {
    const age = Math.max(0, Date.now() - Date.parse(event.time));
    if (event.type === "run_started") {
      this.started = performance.now() - age;
      this.started_time = event.time;
      this.cook_path = event.cook_path;
    } else if (event.type === "run_finished") {
      const { status, error, outputs, usage } = event;
      const elapsed_ms = Date.parse(event.time) - Date.parse(this.started_time);
      Object.assign(this, { status, error, outputs, usage, elapsed_ms });
      this.close();
      this.on_change("graph");
      if (this.partial) this.settle();
      return;
    } else if (event.type === "nodes_added") {
      this.on_change("graph");
      return;
    } else {
      this.receive_node(event, age);
    }
    this.on_change("status");
  }

  /** Learn which nodes still have a result, among those that this run did not cook. */
  async settle() {
    try {
      const statuses = await request(`runs/${this.run_id}/nodes`);
      // After a change of the graph, the page knows better what is still right.
      if (this.detached) return;
      for (const { node_path: path, status, ...rest } of statuses) {
        const known = this.nodes.get(path);
        if (["idle", "dirty"].includes(status)) {
          if (known?.status !== "cooked") continue;
          for (const other of [...this.nodes.keys()]) {
            if (other === path || other.startsWith(`${path}/`)) this.nodes.delete(other);
          }
        } else if (!known) this.nodes.set(path, { path, status, ...rest, logs: [], chunks: {} });
      }
      this.on_change("status");
    } catch (error) {
      console.warn(`Some results are not shown: ${error.message}`);
    }
  }

  receive_node(event, age) {
    // What an earlier run said of the node is over.
    if (event.type === "node_queued") this.nodes.delete(event.node_path);
    const node = this.node(event.node_path);
    if (event.type === "node_queued") node.status = "queued";
    else if (event.type === "node_log") node.logs.push(event);
    else if (event.type === "node_chunk") {
      node.chunks[event.port] = (node.chunks[event.port] ?? "") + event.value;
    } else if (event.type === "node_started") {
      node.status = "cooking";
      node.started = performance.now() - age;
    } else {
      const { status, from_cache, reason, cook_id, error, traceback, timing, usage } = event;
      Object.assign(node, { status, from_cache, reason, cook_id, error, traceback, timing, usage });
    }
  }

  /** Return the nodes directly inside another one, in order. */
  inside(path) {
    const depth = path.split("/").length + 1;
    return [...this.nodes.values()]
      .filter((node) => node.path.startsWith(`${path}/`) && node.path.split("/").length === depth)
      .sort((a, b) => a.path.localeCompare(b.path, "en", { numeric: true }));
  }

  /** Return the nodes that made one fail: those inside it, or itself. */
  failures_of(path) {
    const failed = [...this.nodes.values()].filter((node) => node.status === "failed");
    const is_inside = (node, other) => node.path.startsWith(`${other}/`);
    return failed.filter((node) => (node.path === path || is_inside(node, path))
      && !failed.some((other) => is_inside(other, node.path)));
  }

  /** Return the errors, logs and tracebacks that explain why a node failed. */
  failure_text(path) {
    const failures = this.failures_of(path);
    const texts = failures.slice(0, MAX_ITEMS).map(({ error, logs, traceback }) => [
      error, logs.map((item) => `${item.level}: ${item.message}`).join("\n"), traceback,
    ].filter(Boolean).join("\n\n"));
    const more = failures.length - texts.length;
    return [...texts, more > 0 ? `${more} more failed.` : ""].filter(Boolean).join("\n\n\n");
  }

  /** Return the cook record of a node, or undefined until it is loaded. */
  record(path) {
    const cook_id = this.nodes.get(path)?.cook_id;
    if (!cook_id) return undefined;
    if (!this.records.has(cook_id)) {
      this.records.set(cook_id, undefined);
      request(`runs/${this.run_id}/artifacts/${cook_id}`)
        .catch((error) => ({ failure: error.message, outputs: {}, inputs: {} }))
        .then((record) => {
          this.records.set(cook_id, record);
          this.on_change("status");
        });
    }
    return this.records.get(cook_id);
  }

  /** Return a message by digest, or undefined until it is loaded. */
  message(digest) {
    if (!this.messages.has(digest)) {
      this.messages.set(digest, undefined);
      request(`runs/${this.run_id}/messages/${digest}`)
        .catch((error) => ({ role: "missing", content: error.message }))
        .then((message) => {
          this.messages.set(digest, message);
          this.on_change("status");
        });
    }
    return this.messages.get(digest);
  }

  /** Return a value with its messages, which records only refer to, once loaded. */
  with_messages(value) {
    if (Array.isArray(value)) return value.map((item) => this.with_messages(item));
    if (!value || typeof value !== "object") return value;
    if (!("$ref" in value)) {
      return Object.fromEntries(Object.entries(value).map(([key, item]) => [key, this.with_messages(item)]));
    }
    if (value.type === "message") return this.message(value.digest) ?? value;
    if (value.type !== "list[message]" || !value.items) return value;
    const messages = value.items.map((digest) => this.message(digest));
    return messages.includes(undefined) ? value : messages;
  }

  /** Return the outputs of a node by port, as far as they are known. */
  outputs_of(node, path) {
    if (node.body && node.type === FOR_EACH) return this.loop_outputs(node.body, path);
    if (node.body) return this.body_outputs(node.body, path);
    if (node.type === AGENT_LOOP) {
      const last = this.inside(path).at(-1);
      const record = last && this.record(`${last.path}/inference`);
      if (!record || record.failure) return {};
      const { text, messages } = record.outputs;
      const usage = this.nodes.get(path)?.usage;
      return { text, messages, steps: this.inside(path).length, ...(usage ? { usage } : {}) };
    }
    return this.record(path)?.outputs ?? {};
  }

  loop_outputs(body, path) {
    const result = {};
    for (const iteration of this.inside(path).slice(0, MAX_ITEMS)) {
      const outputs = this.body_outputs(body, iteration.path);
      for (const [port, value] of Object.entries(outputs)) (result[port] ??= []).push(value);
    }
    return result;
  }

  body_outputs(body, path) {
    const result = {};
    const incomplete = new Set();
    for (const edge of body.edges ?? []) {
      if (edge.replaced_by || !edge.target.startsWith("graph.outputs.")) continue;
      const port = edge.target.split(".")[2];
      const { multiple } = body.outputs?.[port] ?? {};
      const source = follow(body, edge.source);
      const node = (body.nodes ?? []).find((item) => item.name === source.name);
      if (!node) {
        // A value that comes from the inputs of the graph is not known here.
        incomplete.add(port);
        continue;
      }
      const value = this.outputs_of(node, `${path}/${node.name}`)[source.port];
      if (value === undefined) continue;
      if (multiple) (result[port] ??= []).push(value);
      else result[port] = value;
    }
    // A list without some of its values would be wrong.
    for (const port of incomplete) delete result[port];
    return result;
  }
}
