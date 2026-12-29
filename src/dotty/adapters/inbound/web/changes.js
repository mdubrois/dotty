/** Changes the graph, and forgets the results that are no longer right. */

import { group_nodes, leave_groups, ungroup } from "./appearance.js";
import { pin_cards, world_centre } from "./canvas.js";
import { by_id, element } from "./dom.js";
import {
  add_node, connect, disconnect, downstream, file_node_above, find_body, find_node, paste_node,
  remove_node, write_positions,
} from "./edits.js";
import { update_settings } from "./settings.js";
import {
  current_body, design_body, design_node, hold, is_busy, join_path, level_expanded, level_names, level_places,
  level_ports, node_at, selected_card, selected_nodes, state,
} from "./state.js";
import { attempt, draw_changes, forget_drawing, render, select, select_group } from "./view.js";

export async function group_selection() {
  const names = selected_nodes();
  if (!names.length) {
    throw new Error("Select the nodes to group first: Shift and click them, or Shift and drag around them.");
  }
  const index = await change(level_names(), (body) => group_nodes(body, names), [], { cosmetic: true });
  select_group(index);
}

/** Remove the selected group, or take the selected nodes out of theirs. */
export async function ungroup_selection() {
  const { group } = state;
  const names = selected_nodes();
  if (group === null && !names.length) return;
  state.group = null;
  await change(level_names(), (body) => {
    if (group === null) leave_groups(body, names);
    else ungroup(body, group);
  }, [], { cosmetic: true });
}

/** Throw an error if the graph at some level cannot change now. */
export function check_can_change(names) {
  if (is_busy()) throw new Error("Stop the run before changing the graph.");
  const above = file_node_above(state.design.graph, names);
  if (above) throw new Error(`This graph is in ${above.inputs.file}. Open that file to change it.`);
}

/**
 * Change the graph at some level.
 *
 * `edit` receives a copy of the body and of the whole graph. `touched` names the
 * nodes whose results are no longer right, with those after them. A `cosmetic`
 * change only affects how the graph looks: every result stays.
 */
export function change(names, edit, touched = [], { cosmetic = false } = {}) {
  const work = async () => {
    check_can_change(names);
    pin_cards();
    const before = state.design.graph;
    const level = names.join("/");
    const result = await state.design.edit((graph) => {
      const body = find_body(graph, names);
      const made = edit(body, graph);
      // Cards stay where they are when the graph is opened again.
      write_positions(body, state.places.get(level) ?? new Map());
      return made;
    }, level);
    if (cosmetic) {
      // A graph shown by a run has its added nodes: keep it.
      if (state.graph === before) state.graph = state.design.graph;
      update_settings(state.design);
    } else forget_results(names, touched, before);
    show_change(cosmetic);
    return result;
  };
  const result = hold(work());
  state.pending = result.catch(() => {});
  return result;
}

/** Write in the design where the cards of this level are, to save them. */
export function remember_places() {
  return hold(write_places());
}

async function write_places() {
  const names = level_names();
  if (is_busy() || file_node_above(state.design.graph, names)) return;
  if (!level_places().size) return;
  pin_cards();
  const places = level_places();
  const before = state.design.graph;
  const work = state.design.place((graph) => write_positions(find_body(graph, names), places));
  state.pending = work.catch(() => {});
  await work;
  if (state.graph === before) state.graph = state.design.graph;
  update_settings(state.design);
  render();
}

/** Forget the results that a change makes wrong, up to the outputs of the graph. */
function forget_results(names, touched, before) {
  const { run, design } = state;
  if (!run) return;
  Object.assign(run, { detached: true, outputs: {} });
  forget_from(run, names, touched, [before, design.graph]);
}

/** Forget nodes and those after them, as the graphs connect them. */
export function forget_from(run, names, touched, graphs) {
  let changed = touched;
  for (let depth = names.length; depth >= 0; depth -= 1) {
    const above = names.slice(0, depth);
    const after = graphs.map((graph) => find_body(graph, above));
    for (const name of changed) {
      run.forget([...above, name], { inside: depth === names.length });
      for (const body of after) for (const next of downstream(body, name)) run.forget([...above, next]);
    }
    if (!touched.length) return;
    changed = names.slice(depth - 1, depth);
  }
}

/** Show the design after a change, and leave what is no longer in it. */
export function show_change(cosmetic = false) {
  const { design } = state;
  if (!cosmetic) state.graph = design.graph;
  while (state.steps.length && !find_body(state.graph, level_names())) state.steps = state.steps.slice(0, -1);
  if (state.selected && !state.selected.startsWith("graph.") && !node_at(state.selected)) state.selected = null;
  const { edge } = state;
  const kept = edge && current_body().edges.some((item) => item.source === edge.source && item.target === edge.target);
  if (!kept) state.edge = null;
  if (state.group !== null && !design_body().groups?.[state.group]) state.group = null;
  state.picked = new Set([...state.picked].filter((name) => find_node(current_body(), name)));
  if (state.picked.size < 2) state.picked = new Set();
  if (!cosmetic) update_settings(design);
  show_problems();
  draw_changes();
}

export function show_problems() {
  const { problems } = state.design;
  by_id("problems").hidden = !problems.length;
  by_id("problems_title").textContent =
    problems.length === 1 ? "1 thing to fix before running" : `${problems.length} things to fix before running`;
  by_id("problems_list").replaceChildren(...problems.map((problem) => element("li", {}, problem)));
}

/** Add a node of a type, with its corner at a place of the canvas. */
export async function add_type(type, place) {
  const name = await change(level_names(), (body) => {
    const added = add_node(body, type);
    level_places().set(added, place);
    level_expanded().add(added);
    return added;
  });
  select(join_path(state.steps, name));
}

/** Return the place of a new card in the middle of the canvas. */
export function middle_place() {
  const { x, y } = world_centre();
  return free_place({ x: x - 124, y: y - 80 });
}

/** Return a place, moved until no other card has its corner there. */
export function free_place(wanted) {
  const place = { ...wanted };
  const taken = [...level_places().values()];
  while (taken.some((other) => Math.hypot(other.x - place.x, other.y - place.y) < 20)) {
    place.x += 32;
    place.y += 32;
  }
  return place;
}

export function copy_node(name) {
  pin_cards();
  state.copied = {
    node: structuredClone(design_node(name)),
    design: state.design,
    level: level_names().join("/"),
    place: level_places().get(name),
    expanded: level_expanded().has(name),
  };
}

/** Return the action that copies the selected node, or null if there is none. */
export function copy_selected() {
  const card = selected_card();
  return card && design_node(card) ? () => copy_node(card) : null;
}

/** Add the copied node at a place, or next to the original, or in the middle. */
export async function paste_copied(place = null) {
  const { node, design, level, place: origin, expanded } = state.copied;
  const name = await change(level_names(), (body) => {
    const added = paste_node(body, node);
    const is_near = design === state.design && level === level_names().join("/");
    level_places().set(added, place ?? (is_near ? free_place(origin) : middle_place()));
    if (expanded) level_expanded().add(added);
    else level_expanded().delete(added);
    return added;
  });
  select(join_path(state.steps, name));
}

/** Return the port at one end of a new edge, as the edges name it. */
function port_of({ card, side, port }) {
  if (card.kind === "node") {
    const known = level_ports().get(card.id)?.[side]?.[port];
    return { name: card.id, side, port, type: known?.type ?? "any", multiple: known?.multiple ?? false };
  }
  const { type = "any", multiple = false } = current_body()[card.kind]?.[port] ?? {};
  return { name: "graph", side: card.kind, port, type, multiple };
}

export function connect_ports(source, target) {
  const [from, to] = [port_of(source), port_of(target)];
  const touched = to.name === "graph" ? [] : [to.name];
  return change(level_names(), (body) => connect(body, from, to), touched);
}

export function remove_selected() {
  const { edge, group, picked } = state;
  // Deleting a group keeps its nodes.
  if (group !== null) {
    attempt(ungroup_selection());
    return;
  }
  if (picked.size) {
    const names = selected_nodes();
    attempt(change(level_names(), (body) => names.forEach((name) => remove_node(body, name)), names));
    return;
  }
  if (edge) {
    const name = edge.target.split(".")[0];
    const touched = name === "graph" ? [] : [name];
    attempt(change(level_names(), (body) => disconnect(body, edge), touched));
    return;
  }
  const card = selected_card();
  if (!card || card.startsWith("graph.") || card.includes("/")) return;
  attempt(change(level_names(), (body) => remove_node(body, card), [card]));
}

/** Undo or redo a change. The results on the screen may be of another graph. */
export function go_back(direction) {
  return hold(step(direction));
}

async function step(direction) {
  if (is_busy()) throw new Error("Stop the run before changing the graph.");
  if (!(await state.design[direction]())) return;
  // The cards go back to where the graph says, even if the drawing did not know.
  state.places = new Map();
  forget_drawing();
  state.run?.close();
  state.run = null;
  state.epoch += 1;
  show_change();
}
