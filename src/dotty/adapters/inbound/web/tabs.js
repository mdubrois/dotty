/** The graphs that are open, one per tab. Only one is on the screen, in `state`. */

import { fit, show_view, stop_drag, view_now } from "./canvas.js";
import { LABELS } from "./cards.js";
import { show_change, show_problems } from "./changes.js";
import { follow_run, show_missed } from "./cooking.js";
import { Design } from "./design.js";
import { show_graph } from "./documents.js";
import { by_id, element, icon_button } from "./dom.js";
import { without_files } from "./edits.js";
import { close_menu } from "./menu.js";
import { Run } from "./run.js";
import { keep_session, kept_handle, kept_session } from "./session.js";
import { form_now, restore_settings, show_form, written_settings } from "./settings.js";
import { document_now, has_changes, hold, new_document, settled, state } from "./state.js";
import { draw_level, notice_now, notify, READABLE_SCALE, show_nothing, show_parts } from "./view.js";

/** A browser opens 6 connections to a server at most, and each run that cooks takes one. */
const MOST_COOKING = 4;

/**
 * The tabs, from left to right.
 *
 * A tab that is not on the screen has a `session`, to open it again after a reload. It
 * also has its `document`, `form`, `view` and `notice`, unless it was not shown since.
 */
const tabs = [];
/** The tab on the screen. */
let active = null;
/** The tab that people asked for last. It may still be loading. */
let wanted = null;

const run_of = (tab) => (tab === active ? state.run : tab.document?.run);
const file_of = (tab) => (tab === active ? state.file : (tab.document ?? tab.session).file);
const is_changed = (tab) => (tab === active ? has_changes() : tab.session.changed);
const name_of = (tab) => (tab === active ? state.design : tab.session)?.graph.name || "Unnamed graph";

/** Return what opens the graph on the screen again after a reload. */
function session_now() {
  const { design, file, run, steps } = state;
  return {
    address: location.hash,
    graph: without_files(design.graph),
    changed: has_changes(),
    saved: design.saved,
    saved_settings: design.saved_settings,
    path: design.path,
    file: file && { name: file.name, path: file.path, text: file.text, key: file.key },
    settings: written_settings(),
    steps,
    // A run of an older graph is not shown again.
    run_id: run && !run.detached ? run.run_id : null,
    cook_uid: state.cook_uid,
  };
}

/** Keep in its tab what is on the screen, before showing something else. */
function leave() {
  if (!active || !state.design) return;
  Object.assign(active, {
    session: session_now(), document: document_now(), form: form_now(), view: view_now(), notice: notice_now(),
  });
}

/** Put a tab on the screen, or none. The caller then shows its graph, without waiting. */
function enter(tab, address = "") {
  close_menu();
  stop_drag();
  active = tab;
  Object.assign(state, tab?.document ?? new_document());
  history.replaceState(null, "", address || location.pathname);
  notify(tab?.notice);
}

/** Show again a tab that was on the screen before. */
function resume(tab) {
  enter(tab, tab.session.address);
  show_parts(true);
  show_form(tab.form);
  show_problems();
  draw_level();
  show_view(tab.view);
  show_missed();
}

/** A field gives its value when it loses the focus. */
function leave_field() {
  const field = document.activeElement;
  if (field?.matches("input, textarea, select")) field.blur();
}

/** Open a new tab. `show` puts its graph on the screen, without waiting. */
export async function open_tab(show) {
  const tab = {};
  wanted = tab;
  leave_field();
  await settled();
  leave();
  tabs.push(tab);
  enter(tab);
  show();
  tab.box.scrollIntoView({ block: "nearest", inline: "nearest" });
}

/** Show a tab. After a reload, its graph is only opened here. */
export async function go_to_tab(tab) {
  wanted = tab;
  if (tab === active) return;
  leave_field();
  const opened = tab.document ? null : await open_session(tab.session);
  await settled();
  // People may have chosen or closed another tab while this one was coming.
  if (wanted !== tab || tab === active || !tabs.includes(tab)) return;
  leave();
  if (!opened) {
    resume(tab);
    return;
  }
  enter(tab, tab.session.address);
  show_session(tab.session, opened);
  if (tab.session.run_id) await hold(restore_results(tab.session.run_id));
}

async function open_session({ graph, path, saved, file }) {
  const [design, handle] = await Promise.all([Design.open(graph, path), kept_handle(file?.key)]);
  design.saved = saved;
  return { design, file: file && { ...file, handle } };
}

function show_session({ saved_settings, settings, steps, cook_uid }, { design, file }) {
  show_graph({ design }, { file, cook_uid });
  design.saved_settings = saved_settings;
  restore_settings(settings);
  state.steps = steps;
  show_change(true);
  fit(READABLE_SCALE);
}

/** Show the results of a run on the design, if the server still has it. */
async function restore_results(run_id) {
  const { design } = state;
  try {
    const { run, graph } = await Run.open(run_id);
    if (state.design !== design || state.run || design.graph !== state.graph) return;
    Object.assign(state, { run, graph });
    draw_level();
    follow_run(run);
  } catch (error) {
    history.replaceState(null, "", location.pathname);
    notify(`The results of the last run are gone: ${error.message}`);
  }
}

/** Close a tab, and show the one next to it. Asks before losing changes. */
export async function close_tab(tab) {
  leave_field();
  await settled();
  if (!tabs.includes(tab)) return;
  const run = run_of(tab);
  if (run?.cooking) throw new Error(`Stop the run of ${name_of(tab)} before closing its tab.`);
  const question = `The changes to ${name_of(tab)} are not saved. Discard them?`;
  if (is_changed(tab) && !window.confirm(question)) return;
  run?.close();
  const index = tabs.indexOf(tab);
  tabs.splice(index, 1);
  if (tab !== active) {
    draw_tabs();
    return;
  }
  active = null;
  const next = tabs[index] ?? tabs[index - 1];
  if (next?.document) {
    wanted = next;
    resume(next);
    return;
  }
  enter(null);
  show_nothing();
  draw_tabs();
  if (next) await go_to_tab(next);
}

/** Return the tab of a file whose text is the same, or null. */
export async function tab_of_file(handle, text) {
  for (const tab of [...tabs]) {
    const file = file_of(tab);
    if (file?.text !== text) continue;
    const known = file.handle ?? (await kept_handle(file.key));
    if (await known?.isSameEntry(handle)) return tab;
  }
  return null;
}

/** Return the tab that continues a cook graph, or undefined. */
export function tab_of_cook(cook_uid) {
  return tabs.find((tab) => (tab === active ? state : tab.document ?? tab.session).cook_uid === cook_uid);
}

/** Throw an error if the browser cannot follow one more run. */
export function check_can_follow() {
  if (tabs.filter((tab) => run_of(tab)?.cooking).length < MOST_COOKING) return;
  throw new Error(`${MOST_COOKING} graphs are cooking. Wait until one is done, or stop one.`);
}

function show_error(work) {
  work.catch((error) => notify(error.message));
}

function make_box(tab) {
  tab.label = element("span", { className: "name" });
  tab.mark = element("span", { className: "status" });
  tab.button = element("button", { type: "button", className: "quiet", on_click: () => show_error(go_to_tab(tab)) },
    tab.mark, tab.label);
  tab.closer = icon_button("close", "Close", () => show_error(close_tab(tab)));
  tab.box = element("div", {
    className: "graph_tab",
    on_auxclick: (event) => event.button === 1 && show_error(close_tab(tab)),
    // The middle button would start to scroll the page.
    on_mousedown: (event) => event.button === 1 && event.preventDefault(),
  }, tab.button, tab.closer);
}

/**
 * Show the names of the tabs, and what their runs do.
 *
 * The elements stay the same: a click is lost if its button is replaced meanwhile.
 */
export function draw_tabs() {
  const bar = by_id("graph_tabs");
  bar.hidden = !tabs.length;
  for (const tab of tabs) {
    if (!tab.box) make_box(tab);
    const [name, run, changed] = [name_of(tab), run_of(tab), is_changed(tab)];
    const status = run && !run.detached ? run.status : "idle";
    const file = file_of(tab);
    const title = [file?.path ?? file?.name ?? name, LABELS[status], changed ? "Not saved" : ""];
    const label = changed ? `${name} *` : name;
    if (tab.label.textContent !== label) tab.label.textContent = label;
    tab.mark.textContent = status === "idle" ? "" : "●";
    tab.box.dataset.status = status;
    tab.button.title = title.filter(Boolean).join(", ");
    tab.button.setAttribute("aria-label", [name, ...title.slice(1)].filter(Boolean).join(", "));
    tab.button.setAttribute("aria-current", tab === active);
    tab.closer.title = `Close ${name}`;
    tab.closer.setAttribute("aria-label", `Close ${name}`);
  }
  const boxes = tabs.map((tab) => tab.box);
  if (boxes.length !== bar.children.length || boxes.some((box, index) => box !== bar.children[index])) {
    bar.replaceChildren(...boxes);
  }
}

/** Tell whether closing the page would lose changes in a tab. */
export function has_unsaved_tabs() {
  return tabs.some(is_changed);
}

/** Keep every tab, to show them again after a reload. */
export function keep_tabs() {
  const sessions = tabs.map((tab) => (tab === active && state.design ? session_now() : tab.session));
  keep_session({
    address: location.hash,
    active: Math.max(0, tabs.indexOf(active ?? wanted)),
    tabs: sessions,
  });
}

/** Show again the tabs that were open before a reload. Returns the address of that time. */
export async function restore_tabs() {
  const kept = kept_session();
  if (!kept?.tabs.length) return "";
  tabs.push(...kept.tabs.map((session) => ({ session })));
  draw_tabs();
  try {
    await go_to_tab(tabs[kept.active]);
  } catch (error) {
    notify(`This graph cannot be shown again: ${error.message}`);
  }
  return kept.address;
}
