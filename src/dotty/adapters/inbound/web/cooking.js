/** Starts runs and follows them. */

import { reveal } from "./canvas.js";
import { forget_from, show_problems } from "./changes.js";
import { by_id } from "./dom.js";
import { GRAPH_FILE, names_of } from "./edits.js";
import { Run } from "./run.js";
import { read_settings, SettingError, update_settings } from "./settings.js";
import { hold, is_busy, selected_card, set_selection, state } from "./state.js";
import { check_can_follow, draw_tabs } from "./tabs.js";
import { draw_level, notify, refresh, render, render_summary, show_panel, show_tab } from "./view.js";

async function reload_graph(run) {
  try {
    const graph = await run.graph();
    if (state.run !== run) run.missed = true;
    if (state.run !== run || run.detached) return;
    state.graph = graph;
    draw_level();
  } catch (error) {
    notify(`The graph could not be updated: ${error.message}`);
  }
}

export function follow_run(run) {
  run.on_change = (what) => {
    if (state.run !== run) {
      // Its tab is not on the screen.
      if (what === "graph" || !run.cooking) run.missed = true;
      draw_tabs();
      return;
    }
    if (what === "graph") reload_graph(run);
    if (!run.cooking) notify(run.error);
    refresh();
  };
  run.listen();
}

/** Show what the run did while its tab was not on the screen. */
export function show_missed() {
  const { run } = state;
  if (!run?.missed) return;
  run.missed = false;
  if (!run.detached) reload_graph(run);
  if (!run.cooking && run.error) notify(run.error);
}

/** Cook one node, with the nodes before it that have no result. */
export async function cook_node(path) {
  // The browser shows which field is wrong.
  if (!by_id("settings").reportValidity()) return;
  await start_run({ target: path, cook_uid: state.cook_uid });
}

/** Cook what is new or changed in the same cook graph, such as the next turn of a discussion. */
export async function continue_cook() {
  if (!by_id("settings").reportValidity()) return;
  await start_run({ cook_uid: state.cook_uid });
}

/** Before a run, use the graphs of other files as they are now. */
async function read_files_again() {
  const { design } = state;
  if (!JSON.stringify(design.graph).includes(GRAPH_FILE)) return;
  await design.refresh();
  update_settings(design);
  show_problems();
}

/**
 * Cook the graph, or only the node at `target` and what it needs.
 *
 * With `cook_uid`, that cook graph goes on. Otherwise a new one is made.
 */
export function start_run(options = {}) {
  return hold(cook(options));
}

async function cook({ target = null, cook_uid = null }) {
  if (!state.design || is_busy()) return;
  notify(null);
  // Before waiting, so that a second click does not start another run.
  state.starting = true;
  try {
    check_can_follow();
    await state.pending;
    await read_files_again();
    const body = { ...read_settings(), graph_path: state.design.path };
    render_summary();
    const run = await Run.start(body, { target, cook_uid, previous: state.run });
    if (target) {
      const names = names_of(target);
      forget_from(run, names.slice(0, -1), names.slice(-1), [state.design.graph]);
      set_selection({ selected: target });
    }
    state.run?.close();
    Object.assign(state, { run, cook_uid: run.cook_uid, graph: state.design.graph });
    history.replaceState(null, "", `#${run.run_id}`);
    render();
    if (target) reveal(selected_card());
    follow_run(run);
  } catch (error) {
    notify(error.message);
    if (error instanceof SettingError) {
      // The fields are disabled while a run starts, and then take no focus.
      state.starting = false;
      render();
      show_panel(true);
      show_tab("settings");
      error.field.focus();
    }
  } finally {
    state.starting = false;
    render();
  }
}

export async function stop_run() {
  try {
    await state.run.cancel();
  } catch (error) {
    notify(error.message);
  }
}
