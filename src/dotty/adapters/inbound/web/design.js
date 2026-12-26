/** The graph being designed: its changes, their undoing, and its problems. */

import { find_body, find_node, without_files } from "./edits.js";
import { post } from "./run.js";

/** Ask the server what it knows of a graph, whose file may be at a path. */
export function check(graph, path = null) {
  return post("graphs/check", { graph: without_files(graph), graph_path: path });
}

/** A design graph. Every change makes a new description, so it can be undone. */
export class Design {
  constructor(graph, path = null) {
    this.graph = graph;
    /** Where the graph is saved, if it is known: other files are found from there. */
    this.path = path;
    this.saved = Design.text_of(graph);
    this.ports = new Map();
    /** The inputs that must have a value, by the path of their graph. */
    this.needed = {};
    this.problems = [];
    this.past = [];
    this.future = [];
    /** Changes wait for each other, so that none is made on an old graph. */
    this.queue = Promise.resolve();
  }

  /** Open a graph. The server upgrades old descriptions. */
  static async open(graph, path = null) {
    const design = new Design(graph, path);
    const answer = await check(graph, path);
    if (answer.graph) design.graph = answer.graph;
    design.learn(answer);
    design.saved = Design.text_of(design.graph);
    return design;
  }

  /** Return a graph as text, to tell whether it changed since it was saved. */
  static text_of(graph) {
    return JSON.stringify(without_files(graph));
  }

  /** Read again the files that nodes name. They may have changed. */
  refresh() {
    return this.enqueue(async () => {
      const answer = await check(this.graph, this.path);
      this.graph = without_files(this.graph);
      this.learn(answer);
    });
  }

  get changed() {
    return Design.text_of(this.graph) !== this.saved;
  }

  learn(answer) {
    this.problems = answer.problems;
    if (!answer.graph) return;
    this.ports = new Map(Object.entries(answer.ports));
    this.needed = answer.needed_inputs;
    // The graphs of files are shown inside their node. They are never saved there.
    for (const [path, body] of Object.entries(answer.files)) {
      const names = path.split("/");
      find_node(find_body(this.graph, names.slice(0, -1)), names.at(-1)).body = body;
    }
  }

  /**
   * Change the graph.
   *
   * `change` receives a copy. If it returns an edge, the server must accept it;
   * otherwise nothing changes and this throws. `path` is the level of the edge.
   */
  edit(change, path = "") {
    return this.enqueue(async () => {
      const edited = structuredClone(this.graph);
      const result = change(edited);
      const graph = without_files(edited);
      const answer = await check(graph, this.path);
      const refused = answer.refused_edges.find(
        (edge) => edge.path === path && edge.source === result?.source && edge.target === result?.target,
      );
      if (refused) throw new Error(`${result.source} cannot go to ${result.target}: ${refused.problem}.`);
      this.past.push(this.graph);
      this.future = [];
      this.graph = graph;
      this.learn(answer);
      return result;
    });
  }

  /** Name the graph after its file. A name needs no check. */
  rename(name) {
    this.past.push(this.graph);
    this.future = [];
    this.graph = { ...this.graph, name };
  }

  /** Write where the cards of a level are. A position needs no check. */
  place(write) {
    return this.enqueue(async () => {
      const graph = structuredClone(this.graph);
      write(graph);
      if (Design.text_of(graph) === Design.text_of(this.graph)) return;
      this.past.push(this.graph);
      this.future = [];
      this.graph = graph;
    });
  }

  /** Go back to the previous graph, or forward again. Tells if it did. */
  step(from, to) {
    return this.enqueue(async () => {
      if (!from.length) return false;
      const answer = await check(from.at(-1), this.path);
      to.push(this.graph);
      this.graph = without_files(from.pop());
      this.learn(answer);
      return true;
    });
  }

  undo() {
    return this.step(this.past, this.future);
  }

  redo() {
    return this.step(this.future, this.past);
  }

  enqueue(task) {
    const result = this.queue.then(task);
    this.queue = result.catch(() => {});
    return result;
  }
}
