/** The fields that change the selected node, or the ports of the graph. */

import { element, icon_button, port_label, value_text, zone } from "./dom.js";
import { GRAPH_FILE, PYTHON_CODE } from "./edits.js";
import { colored, python_tokens } from "./highlight.js";

const SECRET = /^\$\{ENV_VAR\.[A-Za-z_][A-Za-z0-9_]*\}$/;
const TYPES = ["str", "int", "float", "bool", "any", "list[str]", "list[any]", "message", "list[message]"];

/** Return the value written in a field, or undefined if it is empty. */
function parse_value(text, type) {
  if (text === "") return undefined;
  if (type === "secret") {
    if (SECRET.test(text)) return text;
    throw new Error("Never write a secret here. Name a variable of the server: ${ENV_VAR.MY_KEY}");
  }
  if (type === "str") return text;
  try {
    return JSON.parse(text);
  } catch {
    if (type === "any" || text.includes("${")) return text;
    throw new Error(`This must be ${type}, written as JSON. A text needs quotes.`);
  }
}

/** Return a field that gives its value to `on_value`, and shows its own errors. */
function value_field({ label, note, type, value, empty, on_value }) {
  const text = value === undefined ? "" : value_text(value);
  const problem = element("small", { className: "problem" });
  let field;
  if (type === "bool") {
    const options = [["", empty || "Not set"], ["true", "true"], ["false", "false"]];
    if (text && !["true", "false"].includes(text)) options.push([text, text]);
    field = element("select", {}, ...options.map(([key, name]) => element("option", { value: key }, name)));
  } else {
    field = element("textarea", { rows: 1, spellcheck: false, placeholder: empty });
  }
  field.value = text;
  field.addEventListener("change", async () => {
    problem.textContent = "";
    try {
      await on_value(parse_value(field.value.trim() === "" ? "" : field.value, type));
    } catch (error) {
      problem.textContent = error.message;
    }
  });
  const hint = note ? element("small", {}, note) : null;
  return element("label", { className: "field" }, element("span", {}, label), hint, field, problem);
}

/**
 * Return a text field that keeps its old value when the new one is refused.
 *
 * `on_name` may return the value to show, when it corrects the one it gets.
 */
function name_field(label, value, on_name, properties = {}) {
  const problem = element("small", { className: "problem" });
  const field = element("input", { value, spellcheck: false, "aria-label": label, ...properties });
  field.addEventListener("change", async () => {
    problem.textContent = "";
    try {
      field.value = (await on_name(field.value.trim())) ?? field.value;
    } catch (error) {
      problem.textContent = error.message;
      field.value = value;
    }
  });
  return { field, problem };
}

function default_text(port) {
  const { default: value, required } = port;
  if (required || value === null || value === undefined || value === "") return "";
  // Quotes show the spaces and the line breaks.
  const text = typeof value === "string" && value.trim() !== value ? JSON.stringify(value) : value_text(value);
  return `Default: ${text.slice(0, 60)}`;
}

function edge_rows(edges, actions) {
  return edges.map((edge, index) =>
    element(
      "div",
      { className: "edge_row" },
      element("code", {}, `from ${edge.source.replace(".outputs.", ".").replace("graph.inputs.", "graph input ")}`),
      index ? icon_button("up", `Move ${edge.source} up`, () => actions.move_up(edge)) : null,
      icon_button("close", `Disconnect ${edge.source}`, () => actions.disconnect(edge)),
    ),
  );
}

/** Return a field that picks a color. */
function color_field(value, on_value) {
  const field = element("input", { type: "color", value, on_change: () => on_value(field.value) });
  return element("label", { className: "field color_field" }, element("span", {}, "Color"), field);
}

/** Show colored Python under the text of a field, which is then transparent. */
function color_code(field) {
  const shown = element("pre", { className: "code", "aria-hidden": "true" });
  const scroll = () => {
    shown.scrollTop = field.scrollTop;
    shown.scrollLeft = field.scrollLeft;
  };
  const color = () => {
    // Without a last character, a last empty line would have no height.
    shown.replaceChildren(...colored(python_tokens(field.value)), "\n ");
    scroll();
  };
  field.addEventListener("input", color);
  field.addEventListener("scroll", scroll);
  color();
  return element("div", { className: "code_editor" }, shown, field);
}

/** Return a field to write code in. Tab indents, and Escape then Tab leaves it. */
function code_field({ label, note, value, is_python, on_value }) {
  const problem = element("small", { className: "problem" });
  const field = element("textarea", { rows: 8, spellcheck: false, className: "code", value: value ?? "" });
  let leaving = false;
  field.addEventListener("keydown", (event) => {
    if (event.key === "Tab" && !event.shiftKey && !leaving) {
      event.preventDefault();
      // Unlike setRangeText, this can be undone and counts as a change.
      document.execCommand("insertText", false, "    ");
    }
    leaving = event.key === "Escape";
  });
  field.addEventListener("change", async () => {
    problem.textContent = "";
    try {
      await on_value(field.value);
    } catch (error) {
      problem.textContent = error.message;
    }
  });
  return element("label", { className: "field" }, element("span", {}, label), element("small", {}, note),
    is_python ? color_code(field) : field, problem);
}

/** Return the fields of a node. */
export function node_fields(node, ports, edges, actions) {
  const { field, problem } = name_field("Node name", node.name, actions.rename);
  const inputs = Object.entries(ports?.inputs ?? {}).map(([name, port]) => {
    const entering = edges.filter((edge) => edge.target === `${node.name}.inputs.${name}`);
    const label = port_label(name, port);
    const note = [name, port.type, port.required ? "required" : "", port.description].filter(Boolean).join(", ");
    if (entering.length) {
      const title = element("span", {}, label);
      return element("div", { className: "field" }, title, element("small", {}, note), ...edge_rows(entering, actions));
    }
    if (port.verbatim) {
      const value = node.inputs?.[name];
      const is_python = node.type === PYTHON_CODE;
      return code_field({ label, note, value, is_python, on_value: (text) => actions.set_input(name, text) });
    }
    const field = value_field({
      label,
      note,
      type: port.type,
      value: node.inputs?.[name],
      empty: default_text(port),
      on_value: (value) => actions.set_input(name, value),
    });
    if (node.type !== GRAPH_FILE || name !== "file") return field;
    const choose = element("button", { type: "button", on_click: actions.choose_file }, "Choose a file");
    return element("div", { className: "file_field" }, field, choose);
  });
  return [
    zone("h3", "name", "Name", field, problem, color_field(actions.color, actions.set_color)),
    inputs.length
      ? zone("h3", "inputs", "Inputs", ...inputs)
      : element("p", { className: "hint" }, "This node has no inputs."),
    ...(actions.ports
      ? ["inputs", "outputs"].flatMap((side) =>
          port_fields(side, node.ports?.[side] ?? {}, actions.ports(side), { own: true }))
      : []),
    element("button", { type: "button", className: "danger", on_click: actions.remove }, "Delete node"),
  ];
}

/**
 * Return the fields of the inputs or outputs of a graph, or of the ports that a node
 * declares, with `own`. Those of a node have their value among its inputs. `needed` has
 * the names of the inputs that must have a value.
 */
export function port_fields(side, ports, actions, { own = false, needed = [] } = {}) {
  const kind = side === "inputs" ? "input" : "output";
  const rows = Object.entries(ports).map(([name, port]) => {
    const line = (title, value, on_value, properties) => {
      const { field, problem } = name_field(`${title} of ${name}`, value, on_value, properties);
      return element("label", { className: "field" }, element("span", {}, title), field, problem);
    };
    const type = line("Type", port.type, (value) => actions.set(name, "type", value));
    type.querySelector("input").setAttribute("list", `${side}_types`);
    const first = side === "inputs" && !own
      ? value_field({
          label: "Default",
          type: port.type,
          value: port.default,
          empty: needed.includes(name) ? "None: required to run" : "None: optional",
          on_value: (value) => actions.set(name, "default", value),
        })
      : null;
    return element(
      "div",
      { className: "port" },
      element("div", { className: "value_head" }, element("h4", {}, port_label(name, port)),
        icon_button("close", `Remove ${name}`, () => actions.remove(name))),
      line("Label", port.label ?? "", (value) => actions.set(name, "label", value || undefined), {
        placeholder: port_label(name, null),
      }),
      line("Technical name", name, (value) => actions.rename(name, value)),
      type,
      ...(first ? [first] : []),
    );
  });
  const known = element("datalist", { id: `${side}_types` }, ...TYPES.map((value) => element("option", { value })));
  const add = element("button", { type: "button", on_click: actions.add }, `Add ${kind}`);
  const title = side === "inputs" ? "Inputs" : "Outputs";
  return [zone("h3", side, own ? `${title} of this node` : title, ...rows, add, known)];
}

/** Return the fields of a group. */
export function group_fields(group, actions) {
  const { field, problem } = name_field("Group name", group.name, async (name) => {
    if (!name) throw new Error("A group needs a name.");
    await actions.set("name", name);
    return name;
  });
  const description = element("textarea", { rows: 2, value: group.description ?? "", "aria-label": "Description" });
  description.addEventListener("change", () => actions.set("description", description.value.trim() || undefined));
  return [
    zone("h3", "name", "Name", field, problem),
    zone("h3", "about", "Description", description),
    zone("h3", "options", "Look", color_field(group.color ?? "#888888", (value) => actions.set("color", value))),
    element("button", { type: "button", className: "danger", on_click: actions.ungroup }, "Ungroup"),
  ];
}
