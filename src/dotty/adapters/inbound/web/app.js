/** The page: its keys and buttons, and what it shows again after a reload. */

import { fit, focus_card, start_canvas, to_world } from "./canvas.js";
import {
  add_type, copy_selected, go_back, group_selection, middle_place, paste_copied, remove_selected,
  ungroup_selection,
} from "./changes.js";
import { continue_cook, start_run, stop_run } from "./cooking.js";
import { choose_cook, open_file, open_run, save_graph, start_from_scratch } from "./documents.js";
import { by_id } from "./dom.js";
import { ask_file, can_write, dropped_file } from "./files.js";
import { dragged_type, is_node_drag, start_library } from "./library.js";
import { start_menu } from "./menu.js";
import { search_node } from "./menus.js";
import { save_picture } from "./picture.js";
import { start_resizing } from "./resize.js";
import { request } from "./run.js";
import { selected_card, state } from "./state.js";
import { has_unsaved_tabs, keep_tabs, restore_tabs } from "./tabs.js";
import {
  attempt, go_up, notify, refresh, render_summary, select, show_panel, show_right_panel, show_tab,
} from "./view.js";

/**
 * React to the keys: A, F, Delete, Ctrl or Command with S, C, V, Z and Y, and Ctrl
 * with A and B.
 */
function on_key(event) {
  if (!state.design || event.altKey) return;
  const key = event.key.toLowerCase();
  const typing = event.target.closest("input, textarea, select");
  let action = null;
  if (event.ctrlKey || event.metaKey) {
    if (key === "s") action = () => attempt(save_graph(event.shiftKey ? "elsewhere" : "here"));
    else if (typing) return;
    // Ctrl only: Command and A still selects the text of the page on a Mac. A button
    // that is disabled ignores the click: without a selection, there is no panel.
    else if (event.ctrlKey && !event.shiftKey && (key === "a" || key === "b")) {
      action = () => by_id(key === "b" ? "settings_button" : "details_button").click();
    }
    else if (key === "z") action = () => attempt(go_back(event.shiftKey ? "redo" : "undo"));
    else if (key === "y") action = () => attempt(go_back("redo"));
    else if (key === "g") action = () => attempt(event.shiftKey ? ungroup_selection() : group_selection());
    else if (event.shiftKey) return;
    // Text that is selected, such as a result, is copied by the browser.
    else if (key === "c" && window.getSelection().isCollapsed) action = copy_selected();
    else if (key === "v" && state.copied) action = () => attempt(paste_copied());
  } else if (typing) return;
  // Elsewhere, and with Shift, Tab moves the focus as usual.
  else if (key === "tab") {
    const in_graph = event.target === document.body || by_id("canvas").contains(event.target);
    if (in_graph && !event.shiftKey) action = () => attempt(search_node());
  }
  // A node inside a container is shown by its container.
  else if (key === "a") action = () => fit();
  else if (key === "f") action = () => focus_card(selected_card()?.split("/")[0]);
  else if (key === "u" && state.steps.length) action = go_up;
  else if (key === "escape") action = () => select(null);
  else if (key === "delete" || key === "backspace") action = remove_selected;
  if (!action) return;
  event.preventDefault();
  action();
}

function start_dropping() {
  const overlay = by_id("drop_overlay");
  const has_file = (event) => event.dataTransfer?.types.includes("Files");
  const on_canvas = (event) => by_id("canvas").contains(event.target);
  window.addEventListener("dragover", (event) => {
    if (is_node_drag(event) && on_canvas(event)) event.preventDefault();
    if (!has_file(event)) return;
    event.preventDefault();
    overlay.hidden = false;
  });
  window.addEventListener("dragleave", (event) => {
    if (!event.relatedTarget) overlay.hidden = true;
  });
  window.addEventListener("drop", (event) => {
    const type = dragged_type(event);
    if (type && on_canvas(event)) {
      event.preventDefault();
      const { x, y } = to_world(event.clientX, event.clientY);
      attempt(add_type(type, { x: x - 60, y: y - 20 }));
    }
    if (!has_file(event)) return;
    event.preventDefault();
    overlay.hidden = true;
    attempt(dropped_file(event.dataTransfer).then(open_file));
  });
}

/** Show again the tabs of before a reload, and the run named in the address. */
async function restore_page() {
  // Showing a tab changes the address.
  const { hash } = location;
  const address = await restore_tabs();
  if (!hash || hash === address) return;
  try {
    await open_run(hash.slice(1));
  } catch (error) {
    notify(`The run of this address cannot be shown: ${error.message}`);
  }
}

/** Show the version of the server next to the name of the page. */
async function show_version() {
  const { version } = await request("version");
  by_id("app_version").textContent = `v${version}`;
}

function start_page() {
  start_canvas();
  start_resizing();
  start_menu();
  start_dropping();
  const choose = () => {
    if (can_write()) attempt(ask_file().then(open_file));
    else by_id("file_input").click();
  };
  const listen = (id, type, action) => by_id(id).addEventListener(type, action);
  listen("new_button", "click", () => attempt(start_from_scratch()));
  listen("scratch_button", "click", () => attempt(start_from_scratch()));
  listen("open_button", "click", choose);
  listen("cooks_button", "click", () => attempt(choose_cook()));
  listen("continue_button", "click", continue_cook);
  listen("choose_button", "click", choose);
  listen("save_button", "click", () => attempt(save_graph()));
  listen("version_button", "click", () => attempt(save_graph("version")));
  listen("picture_button", "click", () => attempt(save_picture(state.design.graph.name)));
  listen("file_input", "change", (event) => {
    open_file(event.target.files[0]);
    event.target.value = "";
  });
  listen("settings", "submit", (event) => {
    event.preventDefault();
    start_run();
  });
  for (const type of ["input", "click"]) listen("settings", type, () => state.design && render_summary());
  // The browser cannot point at a field that is wrong in a collapsed panel.
  by_id("settings").addEventListener("invalid", () => {
    show_panel(true);
    show_tab("settings");
  }, true);
  listen("settings_button", "click", () => show_panel(by_id("side").hidden));
  listen("details_button", "click", () => show_right_panel(!state.details_open));
  listen("settings_tab", "click", () => show_tab("settings"));
  listen("library_tab", "click", () => show_tab("library"));
  listen("canvas", "pointermove", ({ clientX: x, clientY: y }) => { state.pointer = { x, y }; });
  listen("canvas", "pointerleave", () => { state.pointer = null; });
  listen("stop_button", "click", stop_run);
  listen("notice_close", "click", () => notify(null));
  document.addEventListener("keydown", on_key);
  window.addEventListener("beforeunload", (event) => {
    if (has_unsaved_tabs()) event.preventDefault();
  });
  window.addEventListener("pagehide", keep_tabs);
  setInterval(() => state.run?.cooking && refresh(), 100);
  attempt(show_version());
  attempt(start_library((type) => attempt(add_type(type, middle_place()))));
  attempt(restore_page());
}

start_page();
