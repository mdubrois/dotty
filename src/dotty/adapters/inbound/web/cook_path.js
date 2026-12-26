/** The file of the cook graph on the screen, above the graph. */

import { by_id, copy_button, element } from "./dom.js";
import { request } from "./run.js";

let shown = null;

/** Show the file of a cook graph, or nothing without one. */
export async function show_cook_path(cook_uid) {
  if (cook_uid === shown) return;
  shown = cook_uid;
  const bar = by_id("cook_path");
  bar.hidden = true;
  if (!cook_uid) return;
  try {
    const { file, path } = await request(`cooks/${encodeURIComponent(cook_uid)}`);
    // Another graph may have been opened meanwhile.
    if (shown !== cook_uid) return;
    bar.replaceChildren(element("code", { title: path }, file), copy_button("Copy the full path", path));
    bar.hidden = false;
  } catch (error) {
    console.warn(`The path of the cook is not shown: ${error.message}`);
  }
}
