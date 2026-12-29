/** The graph on the screen: what is open, selected and cooking. */

import { find_body, find_node, read_positions } from "./edits.js";
import { savable_text } from "./settings.js";

export const FOR_EACH = "builtin:for-each";
export const NO_FIELDS = [];

/** Return what belongs to one graph, before it is opened. Each tab has its own. */
export function new_document() {
  return {
    /** What people change and save. */
    design: null,
    /** What is on the screen: the design, or the graph of a run with its added nodes. */
    graph: null,
    run: null,
    /** The cook graph that this design can continue, even after its run left the screen. */
    cook_uid: null,
    starting: false,
    /** Containers that are open: their node name, and an iteration for a loop. */
    steps: [],
    /** Positions of the cards that were moved, by level. */
    places: new Map(),
    /** Cards that show all their inputs, by level. */
    expanded: new Map(),
    /** Card or path shown in the details panel. */
    selected: null,
    /** Edge that is selected, instead of a card. */
    edge: null,
    /** Node cards that are selected together, when there are several. */
    picked: new Set(),
    /** Place of the selected group in the list of this level. */
    group: null,
    /** Fields of the details panel, kept while what they change is the same. */
    fields: { key: "", list: NO_FIELDS },
    /** Goes up when the graph changes under the fields, as when undoing. */
    epoch: 0,
    /** The last change, to wait for before cooking or saving. */
    pending: Promise.resolve(),
    /** The file of the graph: its `name`, `path` and `text`, and a `handle` to write in it. */
    file: null,
  };
}

/** The graph of the tab on the screen, and what all the tabs share. */
export const state = {
  ...new_document(),
  /** Whether the panel on the right may show. */
  details_open: true,
  /** The node that was copied, and where it was. Kept when another graph opens. */
  copied: null,
  /** Where the pointer is on the screen, while it is over the canvas. */
  pointer: null,
};

/** Return what `state` holds of the graph on the screen, to keep it in its tab. */
export function document_now() {
  return Object.fromEntries(Object.keys(new_document()).map((name) => [name, state[name]]));
}

/** Work that uses `state` after waiting, and so needs its graph to stay on the screen. */
const held = new Set();

/** Keep the graph on the screen until some work is done. Returns that work. */
export function hold(work) {
  const done = work.catch(() => {}).then(() => held.delete(done));
  held.add(done);
  return work;
}

/** Wait until another graph can be shown. Work that is held must not call this. */
export async function settled() {
  do {
    await Promise.all(held);
    // What waits for that work goes on first, and may start more.
    await new Promise((resolve) => setTimeout(resolve));
  } while (held.size);
}

/** Tell whether something would be lost without saving, in the graph or the settings. */
export function has_changes() {
  const { design } = state;
  return Boolean(design) && (design.changed || savable_text() !== design.saved_settings);
}

export function is_busy() {
  return state.starting || Boolean(state.run?.cooking);
}

export function current_body() {
  return state.steps.reduce((body, step) => find_node(body, step.name).body, state.graph);
}

export function level_names() {
  return state.steps.map((step) => step.name);
}

/** Return the value of a map for the current level, making it if needed. */
function of_level(map, make) {
  const level = level_names().join("/");
  if (!map.has(level)) map.set(level, make());
  return map.get(level);
}

export const level_places = () => of_level(state.places, () => read_positions(design_body()));
export const level_expanded = () => of_level(state.expanded, () => new Set());

export function join_path(steps, name) {
  const parts = steps.flatMap((step) => (step.iteration === null ? [step.name] : [step.name, step.iteration]));
  return [...parts, ...(name ? [name] : [])].join("/");
}

/** Return the description of a node from its path, if the graph has it. */
export function node_at(path) {
  let node = null;
  let body = state.graph;
  for (const name of path.split("/")) {
    if (node?.type === FOR_EACH && /^\d+$/.test(name)) continue;
    node = body && find_node(body, name);
    if (!node) return null;
    body = node.body;
  }
  return node;
}

export function is_iteration(path) {
  return /^\d+$/.test(path.split("/").at(-1));
}

export function level_outputs() {
  if (!state.run) return {};
  if (!state.steps.length) return state.run.outputs;
  return state.run.body_outputs(current_body(), join_path(state.steps));
}

/** Return the body of the design at this level, or what a run shows of it. */
export function design_body() {
  return find_body(state.design.graph, level_names()) ?? current_body();
}

/** Select one thing, and nothing else: a card, an edge, several nodes or a group. */
export function set_selection(chosen = {}) {
  Object.assign(state, { selected: null, edge: null, picked: new Set(), group: null, ...chosen });
}

/** Return the ids of the selected cards. */
export function selected_cards() {
  if (state.picked.size) return state.picked;
  const card = selected_card();
  return new Set(card === null ? [] : [card]);
}

/** Return the selected nodes that are part of the design. */
export function selected_nodes() {
  return [...selected_cards()].filter((name) => design_node(name));
}

/** Return the id of the selected card, or null if this level does not show it. */
export function selected_card() {
  const { selected } = state;
  if (selected === null || selected.startsWith("graph.")) return selected;
  const prefix = join_path(state.steps, "x").slice(0, -1);
  return selected.startsWith(prefix) ? selected.slice(prefix.length) : null;
}

/** Return the ports of the nodes of this level, by name. */
export function level_ports() {
  const names = level_names();
  const start = names.length ? `${names.join("/")}/` : "";
  const own = [...state.design.ports].filter(([path]) => path.startsWith(start));
  return new Map(own.map(([path, ports]) => [path.slice(start.length), ports]));
}

/** Return a node of the design at the current level. A run may show others. */
export function design_node(name) {
  const body = find_body(state.design.graph, level_names());
  return body && find_node(body, name);
}
