/** Changes to the description of a graph. They only touch the data given. */

import { colors_of, leave_groups, next_color } from "./appearance.js";
import { parse_ref } from "./layout.js";

/** The port that stands for a new port of the graph itself. */
export const NEW_PORT = "+";
/** Type of the nodes whose graph is in another file. */
export const GRAPH_FILE = "builtin:graph-file";
export const PYTHON_CODE = "builtin:python-code";
const NAME = /^[a-z][a-z0-9_]*$/;
const RESERVED = ["graph", "inputs", "outputs"];
/** What a new node of code starts with. */
const CODE = '# Read inputs["name"], then set outputs["name"].\noutputs["result"] = None\n';

/** Return the `uid` of a new graph. Browsers only make one on a safe address. */
export function new_uid() {
  return crypto.randomUUID ? { uid: crypto.randomUUID() } : {};
}

/** Return an empty graph. */
export function new_graph() {
  return {
    schema_version: "1.2.0",
    ...new_uid(),
    name: "untitled",
    description: "",
    version: "0.1.0",
    context_options: {},
    execution: { env: {}, interpreters: {} },
    inputs: {},
    outputs: {},
    nodes: [],
    edges: [],
  };
}

/** Return the names in a path, without the iterations of loops. */
export function names_of(path) {
  return path.split("/").filter((name) => name && !/^\d+$/.test(name));
}

/** Return a node by name, or undefined. */
export function find_node(body, name) {
  return (body?.nodes ?? []).find((node) => node.name === name);
}

/** Return the body inside nested containers, or undefined. */
export function find_body(graph, names) {
  return names.reduce((body, name) => find_node(body, name)?.body, graph);
}

/** Return the node on the way to a level whose graph is in a file, or undefined. */
export function file_node_above(graph, names) {
  const nodes = names.map((name, index) => find_node(find_body(graph, names.slice(0, index)), name));
  return nodes.find((node) => node?.type === GRAPH_FILE);
}

/** Return a graph without those that the server read from other files. */
export function without_files(body) {
  const nodes = (body.nodes ?? []).map((node) => {
    if (!node.body) return node;
    const { body: inner, ...rest } = node;
    return node.type === GRAPH_FILE ? rest : { ...node, body: without_files(inner) };
  });
  return { ...body, nodes };
}

/** Return the names of the nodes after one, at the same level. */
export function downstream(body, name) {
  const found = new Set([name]);
  for (const item of found) {
    for (const edge of body?.edges ?? []) {
      const target = parse_ref(edge.target).name;
      if (parse_ref(edge.source).name === item && target !== "graph") found.add(target);
    }
  }
  found.delete(name);
  return found;
}

/** Return a body as its author wrote it, without what a run added. */
export function strip_generated(body) {
  const nodes = (body.nodes ?? [])
    .filter((node) => !node.generated_by)
    .map(({ forwards, ...node }) => (node.body ? { ...node, body: strip_generated(node.body) } : node));
  const edges = (body.edges ?? [])
    .filter((edge) => !edge.generated_by)
    .map(({ replaced_by, ...edge }) => edge);
  const stripped = { ...body, nodes, edges };
  leave_groups(stripped, (body.nodes ?? []).filter((node) => node.generated_by).map((node) => node.name));
  return stripped;
}

/** Return a text in snake_case: "Été myNode-2" gives "ete_my_node_2". */
function snake_case(text) {
  return text
    .normalize("NFD").replace(/\p{M}/gu, "")
    .replace(/([a-z0-9])([A-Z])/g, "$1_$2").replace(/([A-Z])([A-Z][a-z])/g, "$1_$2")
    .toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "");
}

/**
 * Return the allowed name that is nearest to the one wanted, and not taken.
 *
 * `kind` goes before a name that starts with a digit, and after a reserved one.
 */
export function free_name(taken, wanted, kind = "node") {
  let base = NAME.test(wanted) ? wanted : snake_case(wanted);
  if (!base) throw new Error("A name needs at least one letter from a to z, or a digit.");
  if (/^\d/.test(base)) base = `${kind}_${base}`;
  if (RESERVED.includes(base)) base = `${base}_${kind}`;
  let name = base;
  for (let count = 2; taken.includes(name); count += 1) name = `${base}_${count}`;
  return name;
}

function check_name(name, taken) {
  if (!NAME.test(name) || RESERVED.includes(name)) {
    throw new Error(
      `${name || "An empty name"} is not allowed. Use lowercase letters, digits and _, ` +
        "starting with a letter, and not graph, inputs or outputs.",
    );
  }
  if (taken.includes(name)) throw new Error(`${name} is already used here.`);
}

/** Write in a body where its cards are. `places` has a position by card id. */
export function write_positions(body, places) {
  const ids = ["graph.inputs", "graph.outputs", ...body.nodes.map((node) => node.name)];
  const found = ids.filter((id) => places.has(id))
    .map((id) => [id, [Math.round(places.get(id).x), Math.round(places.get(id).y)]]);
  if (found.length) body.positions = { ...body.positions, ...Object.fromEntries(found) };
}

/** Return the positions of a body as the canvas uses them. */
export function read_positions(body) {
  return new Map(Object.entries(body.positions ?? {}).map(([id, [x, y]]) => [id, { x, y }]));
}

/** Add a node of a type, and return its name. */
export function add_node(body, type) {
  const name = free_name(body.nodes.map((node) => node.name), type.type.split(":")[1]);
  const color = next_color([...colors_of(body).values()]);
  const node = { name, type: type.type, type_version: type.version, color, inputs: {} };
  if (type.declares_ports) {
    node.ports = { inputs: {}, outputs: { result: { type: "any" } } };
    node.inputs.code = CODE;
  }
  if (type.needs_body) {
    const inputs = type.type === "builtin:for-each" ? { item: { type: "str" } } : {};
    node.body = { inputs, outputs: {}, nodes: [], edges: [] };
  }
  body.nodes.push(node);
  return name;
}

/** Add a copy of a node, without edges, and return its name. */
export function paste_node(body, node) {
  const taken = body.nodes.map((item) => item.name);
  const wanted = taken.includes(node.name) ? node.name.replace(/_\d+$/, "") : node.name;
  const name = free_name(taken, wanted);
  body.nodes.push({ ...structuredClone(node), name });
  return name;
}

/** Remove a node and its edges. */
export function remove_node(body, name) {
  // The default color comes from the place of a node: keep those of the others.
  const colors = colors_of(body);
  for (const node of body.nodes) node.color ??= colors.get(node.name);
  leave_groups(body, [name]);
  delete body.positions?.[name];
  body.nodes = body.nodes.filter((node) => node.name !== name);
  body.edges = body.edges.filter(
    (edge) => parse_ref(edge.source).name !== name && parse_ref(edge.target).name !== name,
  );
}

/** Rename a node, and update its edges. */
export function rename_node(body, old, name) {
  check_name(name, body.nodes.map((node) => node.name));
  find_node(body, old).name = name;
  if (body.positions?.[old]) {
    body.positions[name] = body.positions[old];
    delete body.positions[old];
  }
  for (const group of body.groups ?? []) {
    group.nodes = group.nodes.map((item) => (item === old ? name : item));
  }
  for (const edge of body.edges) {
    for (const end of ["source", "target"]) {
      const ref = parse_ref(edge[end]);
      if (ref.name === old) edge[end] = `${name}.${ref.side}.${ref.port}`;
    }
  }
}

/** Set a literal input of a node, or remove it with undefined. */
export function set_input(body, name, port, value) {
  const node = find_node(body, name);
  node.inputs = { ...node.inputs, [port]: value };
  if (value === undefined) delete node.inputs[port];
}

/**
 * Connect two ports. An input that takes one edge loses the edge it had.
 *
 * `source` and `target` have a `name`, a `side`, a `port`, its `type` and
 * whether it is `multiple`. A port of the graph called "+" is created.
 */
export function connect(body, source, target) {
  if (source.name !== "graph" && target.name !== "graph") {
    if (source.name === target.name || downstream(body, target.name).has(source.name)) {
      throw new Error(`${source.name} already depends on ${target.name}: this would make a circle.`);
    }
  }
  const [from, to] = [{ ...source }, { ...target }];
  if (from.port === NEW_PORT && to.port === NEW_PORT) throw new Error("Connect the graph to a node.");
  if (from.port === NEW_PORT) {
    const type = to.multiple ? to.type.replace(/^list\[(.*)\]$/, "$1") : to.type;
    from.port = add_port(body, "inputs", to.port, type);
  }
  if (to.port === NEW_PORT) to.port = add_port(body, "outputs", from.port, from.type);
  const edge = { source: `${from.name}.${from.side}.${from.port}`, target: `${to.name}.${to.side}.${to.port}` };
  if (body.edges.some((item) => item.source === edge.source && item.target === edge.target)) {
    throw new Error("These two ports are already connected.");
  }
  if (!to.multiple) body.edges = body.edges.filter((item) => item.target !== edge.target);
  body.edges.push(edge);
  return edge;
}

const same_edge = (a, b) => a.source === b.source && a.target === b.target;

/** Remove an edge. */
export function disconnect(body, edge) {
  body.edges = body.edges.filter((item) => !same_edge(item, edge));
}

/** Put an edge before the previous one that enters the same port. */
export function move_up(body, edge) {
  const index = body.edges.findIndex((item) => same_edge(item, edge));
  let before = index - 1;
  while (before >= 0 && body.edges[before].target !== edge.target) before -= 1;
  if (before < 0) return;
  [body.edges[before], body.edges[index]] = [body.edges[index], body.edges[before]];
}

/** Add an input or an output to a graph, and return its name. */
export function add_port(body, side, wanted, type = "str") {
  body[side] ??= {};
  const name = free_name(Object.keys(body[side]), wanted, side.slice(0, -1));
  body[side][name] = { type };
  return name;
}

/** Add a port that a node declares, and return its name. */
export function add_node_port(body, name, side, fixed) {
  const node = find_node(body, name);
  node.ports ??= { inputs: {}, outputs: {} };
  const taken = [...fixed, ...Object.keys(node.ports[side] ??= {})];
  const port = free_name(taken, side.slice(0, -1), "port");
  node.ports[side][port] = { type: "str" };
  return port;
}

/** Remove a port that a node declares, with its edges and its value. */
export function remove_node_port(body, name, side, port) {
  delete find_node(body, name).ports[side][port];
  body.edges = body.edges.filter(
    (edge) => ![edge.source, edge.target].includes(`${name}.${side}.${port}`),
  );
  if (side === "inputs") set_input(body, name, port, undefined);
}

/** Rename a port that a node declares, keeping its place, edges and value. */
export function rename_node_port(body, name, side, old, port) {
  const node = find_node(body, name);
  check_name(port, Object.keys(node.ports[side]));
  node.ports[side] = Object.fromEntries(
    Object.entries(node.ports[side]).map(([key, value]) => [key === old ? port : key, value]),
  );
  for (const edge of body.edges) {
    for (const end of ["source", "target"]) {
      if (edge[end] === `${name}.${side}.${old}`) edge[end] = `${name}.${side}.${port}`;
    }
  }
  if (side !== "inputs" || !(old in (node.inputs ?? {}))) return;
  set_input(body, name, port, node.inputs[old]);
  set_input(body, name, old, undefined);
}

/** Change the edges of a graph port, inside the graph and around it. */
function change_port_edges(graph, names, side, port, change) {
  const update = (body, reference) => {
    body.edges = body.edges.flatMap((edge) => {
      const end = ["source", "target"].find((item) => edge[item] === reference);
      return end ? change(edge, end) : [edge];
    });
  };
  update(find_body(graph, names), `graph.${side}.${port}`);
  if (!names.length) return;
  update(find_body(graph, names.slice(0, -1)), `${names.at(-1)}.${side}.${port}`);
}

/** Set one property of a graph port, or remove it with undefined. */
export function set_port(body, side, port, property, value) {
  if (value === undefined) delete body[side][port][property];
  else body[side][port][property] = value;
}

/** Remove a port of the graph at some level, with its edges. */
export function remove_port(graph, names, side, port) {
  delete find_body(graph, names)[side][port];
  change_port_edges(graph, names, side, port, () => []);
  if (names.length && side === "inputs") {
    set_input(find_body(graph, names.slice(0, -1)), names.at(-1), port, undefined);
  }
}

/** Rename a port of the graph at some level, keeping its place. */
export function rename_port(graph, names, side, old, name) {
  const body = find_body(graph, names);
  check_name(name, Object.keys(body[side]));
  body[side] = Object.fromEntries(
    Object.entries(body[side]).map(([key, port]) => [key === old ? name : key, port]),
  );
  change_port_edges(graph, names, side, old, (edge, end) => [
    { ...edge, [end]: `${edge[end].split(".").slice(0, 2).join(".")}.${name}` },
  ]);
  if (!names.length || side !== "inputs") return;
  const parent = find_body(graph, names.slice(0, -1));
  const node = find_node(parent, names.at(-1));
  if (!node.inputs || !(old in node.inputs)) return;
  set_input(parent, node.name, name, node.inputs[old]);
  set_input(parent, node.name, old, undefined);
}
