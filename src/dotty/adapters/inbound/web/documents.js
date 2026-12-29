/** Opens and saves graphs and cooks. */

import { fit } from "./canvas.js";
import { LABELS } from "./cards.js";
import { change, remember_places, show_change, show_problems } from "./changes.js";
import { follow_run } from "./cooking.js";
import { check, Design } from "./design.js";
import { by_id, element } from "./dom.js";
import { new_graph, new_uid, strip_generated, without_files } from "./edits.js";
import {
  ask_file, ask_place, can_write, download, find_place, next_file, next_name, write_file,
} from "./files.js";
import { open_search } from "./menu.js";
import { request, Run } from "./run.js";
import { keep_handle } from "./session.js";
import { graph_to_save, savable_text, show_settings, update_settings } from "./settings.js";
import { hold, is_busy, state } from "./state.js";
import { check_can_follow, go_to_tab, open_tab, tab_of_cook, tab_of_file } from "./tabs.js";
import {
  attempt, draw_breadcrumb, draw_level, notify, READABLE_SCALE, render, show_panel, show_parts, show_tab,
} from "./view.js";

function check_graph(data) {
  if (!data || typeof data !== "object" || !Array.isArray(data.nodes)) {
    throw new Error("This is not a graph file: it has no list of nodes.");
  }
}

/** Return the design in a file, and how it was cooked if it is a cook file. */
export async function design_of(data, path = null) {
  const { cook, uid, ...rest } = data;
  const graph = { inputs: {}, outputs: {}, ...(cook || !uid ? new_uid() : { uid }), ...strip_generated(rest) };
  return { design: await Design.open(graph, path), cook };
}

/**
 * Show a graph in the tab on the screen, which is new.
 *
 * It may come with its `run`, the `graph` of that run, its `file`, and the `cook_uid` of
 * the cook graph to continue.
 */
export function show_graph({ design, cook }, { run = null, graph = design.graph, file = null, cook_uid = null } = {}) {
  Object.assign(state, { design, graph, run, file, cook_uid });
  show_parts(true);
  show_panel(true);
  show_tab("settings");
  show_settings(design, cook, (name, value) =>
    attempt(change([], (body, whole) => { whole[name] = value; })),
  );
  design.saved_settings = savable_text();
  show_problems();
  draw_level();
  fit(READABLE_SCALE);
}

/** Open a file, or the handle of one, which lets the page save in it. */
export async function open_file(source) {
  if (!source) return;
  try {
    const handle = source.getFile ? source : null;
    const text = await (handle ? await handle.getFile() : source).text();
    const data = JSON.parse(text);
    check_graph(data);
    // A cook file goes on where it was, if its results are on this server.
    if (data.cook && (await open_known_cook(data.uid))) return;
    const known = handle && !data.cook && (await tab_of_file(handle, text));
    if (known) {
      await go_to_tab(known);
      return;
    }
    // Saving must never replace a cook file, which holds results.
    const file = data.cook ? null : { handle, name: source.name, text, path: await path_of(source.name, text) };
    if (file) file.key = await keep_handle(handle);
    const opened = await design_of(data, file?.path);
    await open_tab(() => show_graph(opened, { file }));
  } catch (error) {
    const reason = error instanceof SyntaxError ? "it is not valid JSON." : error.message;
    notify(`${source.name} cannot be opened: ${reason}`);
  }
}

/** Open a run that the server has, in a new tab. */
export async function open_run(run_id) {
  const { run, graph } = await Run.open(run_id);
  const opened = await design_of(graph);
  await open_tab(() => {
    show_graph(opened, { run, graph, cook_uid: run.cook_uid });
    history.replaceState(null, "", `#${run.run_id}`);
    follow_run(run);
  });
}

/** Show a cook graph with the results of its last run, to look at it or continue it. */
async function open_cook({ cook_uid, run_id, status }) {
  // Two tabs must not continue the same cook graph.
  const known = tab_of_cook(cook_uid);
  if (known) {
    await go_to_tab(known);
    return;
  }
  if (status === "cooking") check_can_follow();
  if (run_id) {
    await open_run(run_id);
    return;
  }
  const opened = await design_of(await request(`cooks/${encodeURIComponent(cook_uid)}/graph`));
  await open_tab(() => show_graph(opened, { cook_uid }));
}

/** Show the cook graph with a uid. Tells whether the server has it. */
async function open_known_cook(uid) {
  let found = null;
  try {
    found = await request(`cooks/${encodeURIComponent(uid)}`);
  } catch (error) {
    console.info(`This cook file is opened as a new graph: ${error.message}`);
    return false;
  }
  await open_cook(found);
  return true;
}

/** Let people choose a past cook, under its button. */
export async function choose_cook() {
  const cooks = await request("cooks");
  const items = cooks.map((cook) => ({
    label: cook.name || cook.file,
    hint: `${LABELS[cook.status] ?? "Not finished"}, ${new Date(cook.started_at ?? cook.created_at).toLocaleString()}`,
    title: cook.file,
    value: cook,
  }));
  const find = (text) => {
    const words = text.trim().toLowerCase().split(/\s+/);
    return items.filter((item) => {
      const place = `${item.label} ${item.hint} ${item.title}`.toLowerCase();
      return words.every((word) => place.includes(word));
    });
  };
  const { left, bottom } = by_id("cooks_button").getBoundingClientRect();
  open_search("Open a past cook", find, (cook) => attempt(open_cook(cook)), left, bottom + 4, "No cook matches.");
}

export async function start_from_scratch() {
  const design = await Design.open(new_graph());
  await open_tab(() => {
    show_graph({ design });
    show_tab("library");
  });
}

const file_name = (graph) => `${(graph.name || "graph").replace(/[^\w.-]+/g, "_")}.json`;

/** Return the path of a file, or null if it is not known. */
async function path_of(name, text) {
  try {
    return (await find_place(name, text)).path;
  } catch (error) {
    // The name of the file is enough to go on.
    console.info(`The path of ${name} is not known: ${error.message}`);
    return null;
  }
}

/** Remember where the graph was saved. The files that nodes name depend on it. */
async function set_file(file) {
  const { design } = state;
  state.file = file;
  file.key = await keep_handle(file.handle);
  file.path = await path_of(file.name, file.text);
  design.path = file.path;
  await design.refresh();
  if (state.design === design && !is_busy()) show_change();
}

/** Let people choose the graph of a `graph-file` node, and give its path to `use`. */
export async function choose_graph_file(use) {
  const use_file = async (file) => {
    const { path, name } = await find_place(file.name, await file.text());
    if (!path) {
      throw new Error(
        `The server does not find ${file.name}, or finds several copies. Write its path in Graph file.`,
      );
    }
    // A file next to this one is named from here, so that both can move together.
    const folder = state.design.path?.replace(/[^/]*$/, "");
    await use(folder && path.startsWith(folder) ? path.slice(folder.length) : name);
  };
  if (can_write()) {
    attempt(hold(ask_file().then(async (handle) => handle && use_file(await handle.getFile()))));
    return;
  }
  const field = element("input", { type: "file", accept: ".json" });
  field.addEventListener("change", () => field.files[0] && attempt(hold(use_file(field.files[0]))));
  field.click();
}

/** Ask for a new place, and give the graph the name of its file. */
async function choose_place(design) {
  const suggested = file_name(design.graph);
  const handle = await ask_place(suggested);
  if (handle && handle.name !== suggested) {
    const name = handle.name.replace(/\.json$/i, "");
    design.rename(name);
    // An open run shows its own copy of the graph.
    state.graph = { ...state.graph, name };
    update_settings(design);
  }
  return handle;
}

/**
 * Save in the file that was opened, or ask where if there is none.
 *
 * `how` may also be "elsewhere", to ask anyway, or "version", for a new file next to it.
 */
export function save_graph(how = "here") {
  return hold(write_graph(how));
}

async function write_graph(how) {
  // A field gives its value when it loses the focus.
  document.activeElement?.blur();
  await state.pending;
  await remember_places();
  const { design } = state;
  const current = how !== "elsewhere" && state.file?.handle ? state.file : null;
  const opened = how === "version" ? null : current;
  const choose = () => (current ? next_file(current.handle) : choose_place(design));
  const handle = opened?.handle ?? (can_write() ? await choose() : null);
  if (can_write() && !handle) return;
  const written = design.graph;
  const graph = graph_to_save();
  const settings = savable_text();
  const answer = await check(graph, design.path);
  const text = `${JSON.stringify(answer.graph ?? without_files(graph), null, 2)}\n`;
  if (!handle) {
    const name = state.file?.name ?? file_name(graph);
    download(how === "version" ? next_name(name, []) : file_name(graph), text);
    notify("This browser cannot write in the file you opened, so a copy was downloaded. Chrome and Edge can.");
  } else {
    const file = opened ?? { handle, name: handle.name, path: null, text: await (await handle.getFile()).text() };
    if (!(await write_file(file, text))) return;
    if (!opened) attempt(hold(set_file(file)));
  }
  design.saved = Design.text_of(written);
  design.saved_settings = settings;
  draw_breadcrumb();
  render();
}
