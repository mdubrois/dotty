/** The menus of the canvas, and the search of a node type. */

import { leave_groups } from "./appearance.js";
import { to_world } from "./canvas.js";
import {
  add_type, change, check_can_change, copy_node, free_place, group_selection, paste_copied,
  ungroup_selection,
} from "./changes.js";
import { cook_node } from "./cooking.js";
import { by_id } from "./dom.js";
import { find_body, find_node, remove_node } from "./edits.js";
import { find_types } from "./library.js";
import { open_menu, open_search } from "./menu.js";
import { is_busy, join_path, level_names, selected_nodes, state } from "./state.js";
import { attempt, select, select_group } from "./view.js";

export function open_group_menu(index, x, y) {
  select_group(index);
  const disabled = is_busy();
  open_menu("Group", [{
    label: "Ungroup", icon: "group", hint: disabled ? "A run is cooking" : "", disabled,
    action: () => attempt(ungroup_selection()),
  }], x, y);
}

/** Open the menu of the background, to paste at that place. */
export function open_level_menu(x, y) {
  const hint = is_busy() ? "A run is cooking" : state.copied ? state.copied.node.name : "Copy a node first";
  open_menu("Graph", [{
    label: "Paste", icon: "paste", hint, disabled: is_busy() || !state.copied,
    action: () => attempt(paste_copied(to_world(x, y))),
  }], x, y);
}

/** Let people search a node type, to add it where the pointer is or in the middle. */
export async function search_node() {
  check_can_change(level_names());
  const box = by_id("canvas").getBoundingClientRect();
  const { x, y } = state.pointer ?? { x: box.left + box.width / 2, y: box.top + box.height / 3 };
  const corner = to_world(x, y);
  const find = (text) => find_types(text).map((type) => {
    const [hint, label] = type.type.split(":");
    return { label, hint, title: type.description, value: type };
  });
  open_search("Add a node", find, (type) => attempt(add_type(type, free_place(corner))), x, y, "No node matches.");
}

/** Open the menu of a node. Only nodes of the design can cook alone, be copied or deleted. */
export function open_node_menu(card, x, y) {
  const names = [...level_names(), card.id];
  const path = join_path(state.steps, card.id);
  const above = find_body(state.design.graph, names.slice(0, -1));
  const is_added = !(above && find_node(above, card.id));
  const hint = is_busy() ? "A run is cooking" : is_added ? "Added by a run" : "";
  const cooked = ["cooked", "failed"].includes(state.run?.nodes.get(path)?.status);
  const common = { hint, disabled: Boolean(hint) };
  const picked = state.picked.has(card.id) ? selected_nodes() : [card.id];
  const grouped = (find_body(state.design.graph, names.slice(0, -1))?.groups ?? [])
    .some((group) => group.nodes.includes(card.id));
  const look = (edit) => attempt(change(names.slice(0, -1), edit, [], { cosmetic: true }));
  open_menu(`Node ${card.id}`, [
    { ...common, label: cooked ? "Cook again" : "Cook", icon: "cook", action: () => cook_node(path) },
    {
      ...common, label: picked.length > 1 ? `Group ${picked.length} nodes` : "Group", icon: "group",
      action: () => {
        if (picked.length < 2) select(path);
        attempt(group_selection());
      },
    },
    ...(grouped
      ? [{ ...common, label: "Remove from group", icon: "close", action: () => look((body) => leave_groups(body, picked)) }]
      : []),
    {
      label: "Copy", icon: "copy", hint: is_added ? hint : "", disabled: is_added,
      action: () => copy_node(card.id),
    },
    {
      ...common, label: "Delete", icon: "remove", danger: true,
      action: () => attempt(change(names.slice(0, -1), (body) => remove_node(body, card.id), [card.id])),
    },
  ], x, y);
}
