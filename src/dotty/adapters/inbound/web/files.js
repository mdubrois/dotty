/** The files that people open and save. The browser reads and writes them. */

import { post } from "./run.js";

const TYPES = [{ description: "Graph", accept: { "application/json": [".json"] } }];

/** Tell whether this browser can write in the file that was opened. */
export const can_write = () => Boolean(window.showSaveFilePicker);

/** Return the result of a dialog, or null if people close it. */
async function ask(dialog) {
  try {
    return await dialog;
  } catch (error) {
    if (error.name === "AbortError") return null;
    throw error;
  }
}

/** Ask which file to open. Returns its handle, or null. */
export async function ask_file() {
  const handles = await ask(window.showOpenFilePicker({ types: TYPES }));
  return handles?.[0] ?? null;
}

/** Ask where to save. Returns the handle of the file, or null. */
export function ask_place(name) {
  return ask(window.showSaveFilePicker({ suggestedName: name, types: TYPES }));
}

/** The last folder that people let the page write in. */
let folder = null;

/** Return the name after the last version: g.json, then g.v001.json, then g.v002.json. */
export function next_name(name, others) {
  const parts = (text) => text.match(/^(.*?)(?:\.v(\d+))?\.json$/i);
  const stem = parts(name)?.[1] ?? name;
  const versions = others.map(parts).filter((item) => item?.[1] === stem).map((item) => Number(item[2] ?? 0));
  const next = Math.max(0, Number(parts(name)?.[2] ?? 0), ...versions) + 1;
  return `${stem}.v${String(next).padStart(3, "0")}.json`;
}

/**
 * Make the file of the next version, in the folder of a file. Returns its handle, or null.
 *
 * A browser only gives access to a folder that people choose, so it asks the first time.
 */
export async function next_file(handle) {
  const holds = async (place) => (await place?.resolve(handle))?.length === 1;
  if (!(await holds(folder))) {
    const chosen = await ask(window.showDirectoryPicker({ mode: "readwrite", startIn: handle }));
    if (!chosen) return null;
    if (!(await holds(chosen))) throw new Error(`Choose the folder that contains ${handle.name}.`);
    folder = chosen;
  }
  const names = [];
  for await (const name of folder.keys()) names.push(name);
  return folder.getFileHandle(next_name(handle.name, names), { create: true });
}

/**
 * Return what was dropped: a handle if the browser can write there, or a file.
 *
 * It must be called before the event ends.
 */
export async function dropped_file(transfer) {
  const [file] = transfer.files;
  const item = [...transfer.items].find(({ kind }) => kind === "file");
  const handle = can_write() ? await item?.getAsFileSystemHandle?.() : null;
  return handle?.kind === "file" ? handle : file;
}

/** Write in a file, and return whether it was done. People may refuse. */
export async function write_file(file, text) {
  // A handle kept through a reload has lost the right to write.
  const access = await file.handle.requestPermission?.({ mode: "readwrite" });
  if (access && access !== "granted") return false;
  let now = null;
  try {
    now = await (await file.handle.getFile()).text();
  } catch (error) {
    if (error.name !== "NotFoundError") throw error;
    throw new Error(`${file.name} was moved or deleted. Save elsewhere with Ctrl or Command, Shift and S.`);
  }
  const question = `${file.name} was changed by another program since you opened it. Replace it?`;
  if (now !== file.text && !window.confirm(question)) return false;
  const stream = await file.handle.createWritable();
  await stream.write(text);
  await stream.close();
  file.text = text;
  return true;
}

/** Give a new file to the person, in the folder of the downloads. A text is JSON. */
export function download(name, content) {
  const blob = content instanceof Blob ? content : new Blob([content], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  Object.assign(document.createElement("a"), { href: url, download: name }).click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/**
 * Return the `path` of a file, and its `name` from the folder of the graphs.
 *
 * Browsers hide them, so the server looks for the file. Both may be null.
 */
export function find_place(name, text) {
  return post("graphs/locate", { name, text });
}
