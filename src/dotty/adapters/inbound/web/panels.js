/** What the details panel shows, and the fields that change it. */

import { colors_of, set_group } from "./appearance.js";
import { cost_text, label_of, outputs_of, readable, REASONS, time_of } from "./cards.js";
import { change, group_selection, remove_selected, ungroup_selection } from "./changes.js";
import { choose_graph_file } from "./documents.js";
import { duration_text, element } from "./dom.js";
import {
  add_node_port, add_port, disconnect, file_node_above, find_body, find_node, free_name, move_up,
  names_of, PYTHON_CODE, remove_node, remove_node_port, remove_port, rename_node, rename_node_port, rename_port,
  set_input, set_port,
} from "./edits.js";
import { group_fields, node_fields, port_fields } from "./inspector.js";
import { declares_ports } from "./library.js";
import { MAX_ITEMS } from "./run.js";
import {
  current_body, design_body, FOR_EACH, is_busy, is_iteration, level_expanded, level_names, level_outputs,
  level_places, NO_FIELDS, node_at, state,
} from "./state.js";
import { attempt, select } from "./view.js";


/** What the details panel shows of something that is not a node. */
const NO_DETAILS = { status: "idle", time: "", outputs: {}, children: [], logs: [], inputs: {}, execution: {} };

export function picked_details() {
  const names = [...state.picked];
  return {
    ...NO_DETAILS, path: `nodes ${names.join(" ")}`, title: `${names.length} nodes selected`,
    label: "Press Ctrl or Command and G to group them",
    facts: names.map((name, index) => [`Node ${index + 1}`, name]),
    fields: keep_fields(["picked", level_names(), names], () => [
      element("button", { type: "button", on_click: () => attempt(group_selection()) }, "Group"),
      element("button", { type: "button", className: "danger", on_click: remove_selected }, "Delete nodes"),
    ]),
  };
}

export function group_details(index) {
  const group = design_body().groups[index];
  const names = level_names();
  const edit = (change_group) => attempt(change(names, change_group, [], { cosmetic: true }));
  return {
    ...NO_DETAILS, path: `group ${names.join("/")} ${index}`, title: group.name,
    label: `Group of ${group.nodes.length} ${group.nodes.length === 1 ? "node" : "nodes"}`,
    facts: [["Nodes", group.nodes.join(", ")]],
    fields: keep_fields(["group", names, index, group.nodes], () => group_fields(group, {
      set: (property, value) => edit((body) => set_group(body, index, property, value)),
      ungroup: () => attempt(ungroup_selection()),
    })),
  };
}

export function graph_details(side) {
  const root = !state.steps.length;
  const given = side === "inputs" && root ? state.run?.inputs ?? {} : {};
  const ports = current_body()[side] ?? {};
  return {
    ...NO_DETAILS, path: `graph.${side}`, title: `Graph ${side}`,
    label: side === "inputs" ? "Given to the graph" : "Returned by the graph",
    outputs: readable(side === "inputs" ? given : level_outputs()), icon: side, ports,
    facts: is_busy() ? Object.entries(ports).map(([name, port]) => [name, port.type]) : [],
    fields: keep_fields([side, level_names(), ports, needed_here()], () => graph_fields(side, ports)),
  };
}

export function edge_details({ source, target }) {
  return {
    ...NO_DETAILS, path: `${source} ${target}`, title: "Connection", label: "From an output to an input",
    facts: [["From", source], ["To", target]],
    fields: keep_fields([source, target], () => [
      element("button", { type: "button", className: "danger", on_click: remove_selected }, "Disconnect"),
    ]),
  };
}

/** Return the same fields as before, unless they are about something else. */
function keep_fields(about, make) {
  if (is_busy()) return NO_FIELDS;
  const key = JSON.stringify([about, state.epoch]);
  if (key !== state.fields.key) state.fields = { key, list: make() };
  return state.fields.list;
}

/** Return the inputs of the graph of this level that must have a value. */
function needed_here() {
  return state.design.needed[level_names().join("/")] ?? [];
}

function graph_fields(side, ports) {
  const names = level_names();
  if (file_node_above(state.design.graph, names)) return NO_FIELDS;
  const users = (port) =>
    current_body().edges.filter((edge) => edge.source === `graph.${side}.${port}`)
      .map((edge) => edge.target.split(".")[0]);
  const kind = side === "inputs" ? "input" : "output";
  return port_fields(side, ports, {
    add: () => attempt(change(names, (body) => void add_port(body, side, kind))),
    remove: (port) => attempt(change(names, (body, graph) => remove_port(graph, names, side, port), users(port))),
    rename: async (port, typed) => {
      const taken = Object.keys(ports).filter((name) => name !== port);
      const name = free_name(taken, typed, kind);
      if (name !== port) {
        await change(names, (body, graph) => rename_port(graph, names, side, port, name), users(port));
      }
      return name;
    },
    set: (port, property, value) => change(
      names, (body) => set_port(body, side, port, property, value), property === "label" ? [] : users(port),
    ),
  }, { needed: needed_here() });
}

/** Return the fields that change a node, if it is part of the design. */
function fields_of(path) {
  const names = names_of(path);
  const above = names.slice(0, -1);
  const body = find_body(state.design.graph, above);
  const node = find_node(body, names.at(-1));
  if (!node || is_iteration(path) || file_node_above(state.design.graph, above)) return NO_FIELDS;
  const ports = state.design.ports.get(names.join("/"));
  const entering = body.edges.filter((edge) => edge.target.startsWith(`${node.name}.`));
  return keep_fields([path, ports, entering, node.ports], () =>
    node_fields(node, ports, entering, {
      color: colors_of(body).get(node.name),
      set_color: (color) => attempt(change(above, (inner) => {
        find_node(inner, node.name).color = color;
      }, [], { cosmetic: true })),
      ports: declares_ports(node.type) ? (side) => own_port_actions(above, node, ports, side) : null,
      rename: async (typed) => {
        const taken = body.nodes.map((item) => item.name).filter((name) => name !== node.name);
        const name = free_name(taken, typed);
        if (name === node.name) return name;
        await change(above, (inner) => {
          rename_node(inner, node.name, name);
          for (const map of [level_places(), level_expanded()]) {
            if (map.has(node.name)) map.set ? map.set(name, map.get(node.name)) : map.add(name);
          }
        }, [node.name]);
        select([...path.split("/").slice(0, -1), name].join("/"));
        return name;
      },
      set_input: (port, value) => change(above, (inner) => set_input(inner, node.name, port, value), [node.name]),
      choose_file: () => choose_graph_file((name) =>
        change(above, (inner) => set_input(inner, node.name, "file", name), [node.name])),
      disconnect: (edge) => attempt(change(above, (inner) => disconnect(inner, edge), [node.name])),
      move_up: (edge) => attempt(change(above, (inner) => move_up(inner, edge), [node.name])),
      remove: () => attempt(change(above, (inner) => remove_node(inner, node.name), [node.name])),
    }),
  );
}

/** Return what changes the ports that a node declares on one side. */
function own_port_actions(above, node, ports, side) {
  const own = () => Object.keys(node.ports?.[side] ?? {});
  const fixed = () => Object.keys(ports?.[side] ?? {}).filter((name) => !own().includes(name));
  const edit = (change_body) => change(above, change_body, [node.name]);
  return {
    add: () => attempt(edit((body) => void add_node_port(body, node.name, side, fixed()))),
    remove: (port) => attempt(edit((body) => remove_node_port(body, node.name, side, port))),
    rename: async (port, typed) => {
      const taken = [...fixed(), ...own().filter((name) => name !== port)];
      const name = free_name(taken, typed, "port");
      if (name !== port) await edit((body) => rename_node_port(body, node.name, side, port, name));
      return name;
    },
    set: (port, property, value) => edit((body) => set_port(find_node(body, node.name).ports, side, port, property, value)),
  };
}

function usage_facts(usage) {
  if (!usage) return [];
  return [
    ["Model", usage.model],
    ["Tokens", `${usage.input_tokens} in, ${usage.output_tokens} out`],
    ["Cost", cost_text(usage.cost)],
  ];
}

export function node_details(path) {
  const node = node_at(path);
  const info = state.run?.nodes.get(path);
  const loop = is_iteration(path);
  const children = state.run?.inside(path) ?? [];
  const record = info?.cook_id ? state.run.record(path) : null;
  return {
    path,
    is_node: true,
    title: path.split("/").slice(loop ? -2 : -1).join(" / "),
    description: loop ? "" : node?.description,
    status: info?.status ?? "idle",
    label: label_of(info),
    time: time_of(info),
    error: info?.error ?? record?.failure ?? REASONS[info?.reason],
    failure: info?.status === "failed" ? state.run.failure_text(path) : "",
    outputs: readable(outputs_of(path, node)),
    ports: loop ? node?.body?.outputs : state.design.ports.get(names_of(path).join("/"))?.outputs,
    missing: info?.status === "cooked" && record !== undefined ? "No value" : "",
    truncated: !loop && node?.type === FOR_EACH && children.length > MAX_ITEMS,
    children: children.map((child) => ({
      path: child.path, status: child.status, label: label_of(child), time: time_of(child),
    })),
    logs: (info?.logs ?? []).map(({ level, message }) => ({ level, message })),
    inputs: loop ? {} : node?.inputs ?? {},
    code: node?.type === PYTHON_CODE ? "code" : "",
    execution: loop ? {} : node?.execution ?? {},
    can_open: Boolean(node?.body),
    facts: [
      ["Type", node && `${node.type} ${node.type_version ?? ""}`],
      ["Category", node?.category],
      ["Added by", node?.generated_by],
      ["Waited", info?.timing && duration_text(info.timing.wait_ms)],
      ...usage_facts(info?.usage),
      ["Path", path],
    ],
    fields: fields_of(path),
  };
}
