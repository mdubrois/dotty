/** The list of node types that can be added to a graph. */

import { by_id, element, zone } from "./dom.js";
import { request } from "./run.js";

const DRAG_TYPE = "application/x-dotty-node";
let types = [];

/** Return the type of a node that is dragged over or dropped on the page. */
export function dragged_type(event) {
  return types.find((item) => item.type === event.dataTransfer?.getData(DRAG_TYPE));
}

/** Tell whether a node type is being dragged. Its name is hidden until the drop. */
export function is_node_drag(event) {
  return Boolean(event.dataTransfer?.types.includes(DRAG_TYPE));
}

/** Tell whether the nodes of a type declare their own ports. */
export function declares_ports(type) {
  return types.some((item) => item.type === type && item.declares_ports);
}

function type_button(item, on_add) {
  return element(
    "button",
    {
      type: "button",
      className: "node_type",
      draggable: true,
      title: "Drag to the graph, or click to add",
      on_click: () => on_add(item),
      on_dragstart: (event) => {
        event.dataTransfer.setData(DRAG_TYPE, item.type);
        event.dataTransfer.effectAllowed = "copy";
      },
    },
    element("strong", {}, item.type.split(":")[1]),
    element("span", {}, item.description),
  );
}

/** Return the node types that contain every word: by start of the name, then name, then the rest. */
export function find_types(search) {
  const text = search.trim().toLowerCase();
  const words = text.split(/\s+/);
  const has_words = (place) => words.every((word) => place.toLowerCase().includes(word));
  const rank = (item) => {
    const name = item.type.split(":")[1];
    if (name.startsWith(text)) return 0;
    return has_words(name) ? 1 : 2;
  };
  return types
    .filter((item) => has_words(`${item.type} ${item.description} ${item.category}`))
    .sort((a, b) => rank(a) - rank(b));
}

function show(on_add) {
  const found = find_types(by_id("library_search").value);
  const spaces = [...new Set(found.map((item) => item.type.split(":")[0]))];
  by_id("library_list").replaceChildren(
    ...spaces.map((space) =>
      zone(
        "h2",
        "graph",
        space,
        ...found.filter((item) => item.type.startsWith(`${space}:`)).map((item) => type_button(item, on_add)),
      ),
    ),
    ...(found.length ? [] : [element("p", { className: "hint" }, "No node matches.")]),
  );
}

/** Load the node types, and show them. */
export async function start_library(on_add) {
  by_id("library_search").addEventListener("input", () => show(on_add));
  types = (await request("node-types")).filter((item) => item.latest);
  show(on_add);
}
