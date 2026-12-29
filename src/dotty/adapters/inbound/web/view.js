/** Draws the graph and the panels, and selects what is in them. */

import { colors_of } from "./appearance.js";
import { clear, draw, fit, keep_in_place, pin_cards, reveal, update } from "./canvas.js";
import { cost_text, describe_card, LABELS } from "./cards.js";
import { connect_ports, remember_places } from "./changes.js";
import { show_cook_path } from "./cook_path.js";
import { cook_node } from "./cooking.js";
import { hide_details, show_details } from "./details.js";
import { by_id, duration_text, element, icon_button } from "./dom.js";
import { open_group_menu, open_level_menu, open_node_menu } from "./menus.js";
import { edge_details, graph_details, group_details, node_details, picked_details } from "./panels.js";
import {
  current_body, design_body, design_node, FOR_EACH, has_changes, is_busy, join_path, level_expanded,
  level_places, level_ports, node_at, selected_card, selected_cards, set_selection, state,
} from "./state.js";
import { draw_tabs } from "./tabs.js";

export const READABLE_SCALE = 0.55;

let waiting = false;

/** Draw again at the next frame, once whatever the number of events. */
export function refresh() {
  if (waiting) return;
  waiting = true;
  requestAnimationFrame(() => {
    waiting = false;
    render();
  });
}

export function render() {
  if (!state.graph) return;
  const { selected } = state;
  update(describe_card, selected_cards(), state.edge, state.group);
  render_summary();
  const shown = Boolean(state.edge) || state.group !== null || state.picked.size > 0 || selected !== null;
  render_details_button(shown);
  if (!shown || !state.details_open) {
    hide_details();
    return;
  }
  const on_close = () => select(null);
  if (state.edge) show_details(edge_details(state.edge), { on_close });
  else if (state.group !== null) show_details(group_details(state.group), { on_close });
  else if (state.picked.size) show_details(picked_details(), { on_close });
  else {
    const side = selected.startsWith("graph.") ? selected.slice(6) : null;
    show_details(side ? graph_details(side) : node_details(selected), {
      on_close,
      on_open: () => open_container(selected),
      on_child: select,
    });
  }
}

/** Show whether the right panel is open. It is empty without a selection. */
function render_details_button(has_selection) {
  const button = by_id("details_button");
  const open = state.details_open && has_selection;
  const label = !has_selection ? "Select a node to see its details"
    : open ? "Hide the right panel" : "Show the right panel";
  button.disabled = !has_selection;
  button.setAttribute("aria-expanded", open);
  button.setAttribute("aria-label", label);
  button.title = label;
}

export function render_summary() {
  const { run } = state;
  const cooking = is_busy();
  draw_tabs();
  show_cook_path(state.cook_uid);
  const button = by_id("run_button");
  Object.assign(button, { hidden: cooking, disabled: false });
  button.title = state.cook_uid ? "Run everything again, as a new cook" : "Run";
  button.setAttribute("aria-label", button.title);
  button.classList.toggle("primary", !state.cook_uid);
  by_id("continue_button").hidden = cooking || !state.cook_uid;
  by_id("stop_button").hidden = !run?.cooking;
  by_id("settings_fields").disabled = cooking;
  const name = state.design.graph.name || "Unnamed graph";
  by_id("graph_name").textContent = name;
  document.title = `${name} - Dotty`;
  const place = state.file?.path ?? state.file?.name ?? "";
  by_id("graph_path").textContent = place;
  by_id("graph_path").title = place;
  const description = place ? "" : state.graph.description ?? "";
  by_id("graph_description").textContent = has_changes() ? "Not saved" : description;
  const summary = by_id("run_summary");
  if (!run) {
    summary.textContent = "";
    return;
  }
  const spent = run.usage?.spent.total;
  const tokens = spent ? spent.input_tokens + spent.output_tokens : 0;
  const parts = [
    LABELS[run.status],
    duration_text(run.elapsed_ms ?? performance.now() - run.started),
    tokens ? `${tokens} tokens` : "",
    cost_text(spent?.cost),
    run.target ? `only ${run.target}` : "",
    run.detached ? "graph changed since" : "",
  ];
  const text = parts.filter(Boolean).join(" · ");
  if (summary.textContent !== text) summary.textContent = text;
  summary.dataset.status = run.status;
}

/** Show or hide what is only there with a graph. */
export function show_parts(has_graph) {
  const was_empty = by_id("main").classList.contains("empty");
  by_id("main").classList.toggle("empty", !has_graph);
  by_id("drop_hint").hidden = has_graph;
  for (const id of ["settings_button", "details_button", "save_button", "version_button", "zoom", "picture"]) {
    by_id(id).hidden = !has_graph;
  }
  if (!has_graph) show_panel(false);
  else if (was_empty) {
    show_panel(true);
    show_tab("settings");
  }
}

/** Show the page as it is before a graph is opened. */
export function show_nothing() {
  show_parts(false);
  clear();
  hide_details();
  show_cook_path(null);
  for (const id of ["graph_name", "graph_path", "graph_description", "run_summary"]) by_id(id).textContent = "";
  for (const id of ["breadcrumb", "problems", "continue_button", "stop_button"]) by_id(id).hidden = true;
  Object.assign(by_id("run_button"), { hidden: false, disabled: true });
  document.title = "Dotty";
}

/** Return the color of each node of this level, with those that a run added. */
function level_colors() {
  return new Map([...colors_of(current_body()), ...colors_of(design_body())]);
}

let drawn_key = "";

/** Return what the drawing depends on. Values of inputs are not part of it. */
function key_of_level() {
  const { nodes = [], edges, inputs, outputs } = current_body();
  const shapes = nodes.map(({ name, type, generated_by, forwards }) => [name, type, generated_by, forwards]);
  const look = [[...level_colors()], design_body().groups, design_body().positions];
  return JSON.stringify([state.steps, shapes, edges, inputs, outputs, [...level_ports()], [...level_expanded()], look]);
}

export function draw_level() {
  drawn_key = key_of_level();
  const options = {
    places: level_places(), ports: level_ports(), expanded: level_expanded(),
    colors: level_colors(), groups: design_body().groups,
  };
  draw(current_body(), options, {
    on_pick: pick,
    on_box: pick_all,
    on_cook: (card) => {
      if (!is_busy() && design_node(card.id)) attempt(cook_node(join_path(state.steps, card.id)));
    },
    on_select_group: select_group,
    on_moved: () => attempt(remember_places()),
    on_group_menu: open_group_menu,
    on_select: (card) => select(card.kind === "node" ? join_path(state.steps, card.id) : card.id),
    on_open: (card) => open_container(join_path(state.steps, card.id)),
    on_expand: toggle_inputs,
    on_menu: (card, x, y) => (card ? open_node_menu(card, x, y) : open_level_menu(x, y)),
    on_select_edge: (edge) => {
      select(null);
      state.edge = edge;
      render();
    },
    on_connect: (source, target) => attempt(connect_ports(source, target)),
  });
  draw_breadcrumb();
  render();
}

/** Draw the level again only if what the drawing depends on changed. */
export function draw_changes() {
  if (key_of_level() === drawn_key) render();
  else draw_level();
}

/** Make the next `draw_changes` draw everything. */
export function forget_drawing() {
  drawn_key = "";
}

function toggle_inputs(card) {
  pin_cards();
  const expanded = level_expanded();
  if (!expanded.delete(card.id)) expanded.add(card.id);
  draw_level();
}

function go_to(steps) {
  state.steps = steps;
  set_selection();
  draw_level();
  fit(READABLE_SCALE);
}

/** Show the graph that contains this one. */
export function go_up() {
  go_to(state.steps.slice(0, -1));
}

export function draw_breadcrumb() {
  const bar = by_id("breadcrumb");
  bar.hidden = !state.steps.length;
  const link = (label, steps) =>
    element("button", { type: "button", className: "quiet", on_click: () => go_to(steps) }, label);
  const items = [icon_button("up", "Go up (U)", go_up), link(state.graph.name ?? "graph", [])];
  state.steps.forEach((step, index) => {
    items.push("/", link(step.name, state.steps.slice(0, index + 1)));
    if (step.iteration !== null) items.push(iteration_choice(step, index));
  });
  bar.replaceChildren(...items);
}

function iteration_choice(step, index) {
  const before = state.steps.slice(0, index);
  const known = state.run?.inside(join_path(before, step.name)) ?? [];
  const names = known.length ? known.map((item) => item.path.split("/").at(-1)) : ["0"];
  if (!names.includes(step.iteration)) names.push(step.iteration);
  const choice = element(
    "select",
    { "aria-label": `Iteration of ${step.name}` },
    ...names.map((name) => element("option", { value: name }, `iteration ${name}`)),
  );
  choice.value = step.iteration;
  choice.addEventListener("change", () => {
    const steps = state.steps.map((item, place) =>
      place === index ? { ...item, iteration: choice.value } : item,
    );
    go_to(steps);
  });
  // The list grows while the loop cooks.
  choice.addEventListener("pointerdown", () => {
    const now = state.run?.inside(join_path(before, step.name)) ?? [];
    for (const item of now.slice(choice.options.length)) {
      const name = item.path.split("/").at(-1);
      choice.append(element("option", { value: name }, `iteration ${name}`));
    }
  });
  return choice;
}

/** Open the graph inside a container, or inside one iteration of a loop. */
function open_container(path) {
  const steps = [];
  for (const name of path.split("/")) {
    const last = steps.at(-1);
    const is_loop = last && node_at(join_path(steps))?.type === FOR_EACH;
    if (is_loop && last.iteration === null) last.iteration = name;
    else steps.push({ name, iteration: null });
  }
  if (steps.at(-1).iteration === null && node_at(path)?.type === FOR_EACH) {
    steps.at(-1).iteration = "0";
  }
  go_to(steps);
}

export function select(selected) {
  set_selection({ selected });
  render();
  reveal(selected_card());
}

export function select_group(group) {
  set_selection({ group });
  render();
}

/** Select several nodes of this level, or one. */
function select_nodes(names) {
  if (names.length < 2) {
    select(names.length ? join_path(state.steps, names[0]) : null);
    return;
  }
  set_selection({ picked: new Set(names) });
  render();
}

/** Return the names of the selected nodes of this level. */
function picked_names() {
  return [...selected_cards()].filter((name) => !name.startsWith("graph.") && !name.includes("/"));
}

/** Add a node to the selection, or take it out. */
function pick(card) {
  const names = new Set(picked_names());
  if (!names.delete(card.id)) names.add(card.id);
  select_nodes([...names]);
}

/** Add the nodes of a rectangle to the selection. */
function pick_all(found) {
  select_nodes([...new Set([...picked_names(), ...found])]);
}

export function show_right_panel(open) {
  state.details_open = open;
  render();
}

/** Open or collapse the panel on the left. */
export function show_panel(open) {
  const label = open ? "Hide the left panel" : "Show the left panel";
  const button = by_id("settings_button");
  button.setAttribute("aria-expanded", open);
  button.setAttribute("aria-label", label);
  button.title = label;
  keep_in_place(() => (by_id("side").hidden = !open));
}

/** Show one tab of the left panel: "settings" or "library". */
export function show_tab(shown) {
  for (const name of ["settings", "library"]) {
    by_id(name).hidden = name !== shown;
    by_id(`${name}_tab`).setAttribute("aria-selected", name === shown);
  }
}

export function notify(message) {
  by_id("notice").hidden = !message;
  by_id("notice_text").textContent = message ?? "";
}

/** Return the message on the screen, or null. */
export function notice_now() {
  return by_id("notice").hidden ? null : by_id("notice_text").textContent;
}

/** Show why something could not be done. */
export async function attempt(work) {
  try {
    notify(null);
    return await work;
  } catch (error) {
    notify(error.message);
    return undefined;
  }
}
