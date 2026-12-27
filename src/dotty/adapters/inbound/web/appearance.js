/** The colors of nodes and the groups of a graph. They never change a cook. No DOM here. */

export const COLORS = [
  "#4f7cd1", "#d1694f", "#3f9d6b", "#9b62c9", "#c79a26",
  "#2f9fb0", "#cc5890", "#7a8b3a", "#6d6fd6", "#9a7256",
];

/** Return the color of each node of a body: its own, or one from its place. */
export function colors_of(body) {
  return new Map((body.nodes ?? []).map((node, index) => [node.name, node.color ?? COLORS[index % COLORS.length]]));
}

/** Return the color that the fewest nodes or groups have. */
export function next_color(used) {
  const count = (color) => used.filter((item) => item === color).length;
  return COLORS.reduce((best, color) => (count(color) < count(best) ? color : best));
}

/** Take nodes out of their groups. A group without nodes is removed. */
export function leave_groups(body, names) {
  const groups = (body.groups ?? [])
    .map((group) => ({ ...group, nodes: group.nodes.filter((name) => !names.includes(name)) }))
    .filter((group) => group.nodes.length);
  if (groups.length) body.groups = groups;
  else delete body.groups;
}

/** Put nodes in a new group, and return its place in the list. */
export function group_nodes(body, names) {
  leave_groups(body, names);
  const groups = body.groups ?? [];
  const taken = groups.map((group) => group.name);
  let name = "Group";
  for (let count = 2; taken.includes(name); count += 1) name = `Group ${count}`;
  const color = next_color(groups.map((group) => group.color));
  body.groups = [...groups, { name, color, nodes: [...names] }];
  return body.groups.length - 1;
}

/** Remove a group. Its nodes stay. */
export function ungroup(body, index) {
  leave_groups(body, body.groups?.[index]?.nodes ?? []);
}

/** Set the name, description or color of a group, or remove it with undefined. */
export function set_group(body, index, property, value) {
  if (value === undefined) delete body.groups[index][property];
  else body.groups[index][property] = value;
}
