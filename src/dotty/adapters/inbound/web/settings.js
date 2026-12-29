/** The form that says how to cook: inputs, context options, interpreters, env. */

import { by_id, element, port_label, value_text, zone } from "./dom.js";

const RUNTIMES = { python: "Python" };
const SECRET_NAME = /_(KEY|TOKEN|SECRET|PASSWORD)$/i;
const VARIABLE_NAME = /^[A-Za-z_][A-Za-z0-9_]*$/;
const DYNAMIC_VARIABLE = /\$\$\{|\$\{CONTEXT_OPTIONS\.([A-Za-z_][A-Za-z0-9_]*)\}/g;

/** A setting that cannot be used, with the field to correct. */
export class SettingError extends Error {
  constructor(message, field) {
    super(message);
    this.field = field;
  }
}

let form = null;

function text_field(value, properties = {}) {
  return element("textarea", { rows: 1, spellcheck: false, value, ...properties });
}

function labelled(label, field, note) {
  const hint = note ? element("small", {}, note) : null;
  return element("label", { className: "field" }, element("span", {}, label), hint, field);
}

function section(icon_name, title, hint, ...children) {
  const text = hint ? element("p", { className: "hint" }, hint) : null;
  return zone("h2", icon_name, title, text, ...children);
}

/** A list of name and value rows, with a button to add one. */
function make_rows(kind, value_label) {
  const list = element("div", { className: "rows" });
  const rows = [];
  const add = (name = "", value = "") => {
    const row = {
      name: element("input", { value: name, spellcheck: false, "aria-label": `${kind} name`, placeholder: "name" }),
      value: text_field(value, { "aria-label": value_label, placeholder: "value" }),
    };
    const remove = element("button", {
      type: "button",
      className: "quiet",
      "aria-label": `Remove ${kind}`,
      on_click: () => {
        rows.splice(rows.indexOf(row), 1);
        line.remove();
      },
    }, "×");
    const line = element("div", { className: "row" }, row.name, row.value, remove);
    rows.push(row);
    list.append(line);
    return row;
  };
  const button = element(
    "button",
    { type: "button", className: "quiet add", on_click: () => add().name.focus() },
    `Add ${kind}`,
  );
  return { rows, add, node: element("div", {}, list, button) };
}

/** Return the context options that dynamic variables use and that nothing defines. */
function missing_options(graph) {
  const found = new Set();
  const defined = new Set();
  const walk = (body) => {
    Object.keys(body.context_options ?? {}).forEach((name) => defined.add(name));
    for (const node of body.nodes ?? []) {
      for (const match of JSON.stringify(node.inputs ?? {}).matchAll(DYNAMIC_VARIABLE)) {
        if (match[1]) found.add(match[1]);
      }
      if (node.body) walk(node.body);
    }
  };
  walk(graph);
  return [...found].filter((name) => !defined.has(name));
}

function make_inputs(graph, needed, given) {
  return Object.entries(graph.inputs ?? {}).map(([name, port]) => {
    const optional = !needed.includes(name);
    const value = name in given ? given[name] : port.default;
    const field = text_field(value === undefined || value === null ? "" : value_text(value), {
      rows: port.type === "str" ? 2 : 1,
      placeholder: port.type === "str" ? "" : "JSON",
    });
    const note = [name, port.type, optional ? "optional" : "required", port.description];
    return { name, port, optional, field, node: labelled(port_label(name, port), field, note.filter(Boolean).join(", ")) };
  });
}

function make_options(graph, given, added) {
  const values = { ...graph.context_options, ...given };
  const fixed = Object.entries(values).map(([name, value]) => {
    const field = text_field(value_text(value));
    return { name, original: value, field, node: labelled(name, field) };
  });
  const missing = missing_options(graph).filter((name) => !(name in values) && !added.includes(name));
  for (const name of missing) {
    const field = text_field("");
    fixed.push({ name, field, node: labelled(name, field, "used by the graph, no value") });
  }
  return fixed;
}

function make_header(graph, on_header) {
  return ["name", "description", "version"].map((name) => {
    const field = element("input", { value: graph[name] ?? "", spellcheck: false });
    field.addEventListener("change", () => on_header(name, field.value.trim()));
    return labelled(name[0].toUpperCase() + name.slice(1), field);
  });
}

/** Return what is written in the form, to write it again in a new one. */
function written() {
  const texts = (items) => Object.fromEntries(items.map((item) => [item.name, item.field.value]));
  const rows = (items) => items.rows.map((row) => [row.name.value, row.value.value]);
  return {
    inputs: texts(form.inputs),
    options: texts(form.options),
    added: rows(form.added),
    interpreters: Object.fromEntries(form.interpreters.map((item) => [item.runtime, item.field.value])),
    env: rows(form.env),
    inherit: form.inherit.value,
    scheduler: form.scheduler.value,
    parallel: form.parallel.value,
  };
}

/** Return what a file says, in the same form as `written`. */
function from_file(graph, cook) {
  const execution = graph.execution ?? {};
  return {
    inputs: {},
    options: {},
    added: [],
    interpreters: execution.interpreters ?? {},
    env: Object.entries(execution.env ?? {}),
    inherit: (execution.inherit_env ?? []).join(", "),
    scheduler: cook?.scheduler ?? "",
    parallel: cook?.max_parallel ?? 4,
  };
}

/** Tell which parts of a graph the form depends on. */
function key_of(graph, needed) {
  const { name, description, version, inputs, context_options } = graph;
  return JSON.stringify([name, description, version, inputs, context_options, missing_options(graph), needed]);
}

/** Update the form after a change of the design, keeping what is written in it. */
export function update_settings({ graph, needed }) {
  Object.assign(form, { graph, needed: needed[""] ?? [] });
  if (key_of(graph, form.needed) !== form.key) build(graph, written());
}

/** Return as text what the form adds to a saved graph, to tell whether it changed. */
export function savable_text() {
  const { options, added, interpreters, env, inherit } = written();
  // An option that has no value yet is not saved, nor is an empty row.
  for (const { name, original, field } of form.options) {
    if (original === undefined && field.value === "") delete options[name];
  }
  const filled = (rows) => rows.filter(([name, value]) => name || value);
  return JSON.stringify({ options, added: filled(added), interpreters, env: filled(env), inherit });
}

/** Return what is written in the form, without what looks like a secret. */
export function written_settings() {
  const values = written();
  return { ...values, env: values.env.filter(([name]) => !SECRET_NAME.test(name.trim())) };
}

/** Write again in the form what `written_settings` returned. */
export function restore_settings(values) {
  build(form.graph, values);
}

/** Return the form with its fields, to show it again with `show_form`. */
export function form_now() {
  return { form, sections: [...by_id("settings_fields").children] };
}

/** Show a form again, with what is written in it. */
export function show_form(kept) {
  form = kept.form;
  by_id("settings_fields").replaceChildren(...kept.sections);
}

/** Show the settings of a design, filled with what its file says. */
export function show_settings({ graph, needed }, cook, on_header) {
  form = { cook, on_header, needed: needed[""] ?? [] };
  build(graph, from_file(graph, cook));
}

function build(graph, old) {
  const { cook, on_header, needed } = form;
  const inputs = make_inputs(graph, needed, cook?.inputs ?? {});
  const options = make_options(graph, cook?.context_options, old.added.map(([name]) => name));
  for (const { name, field } of inputs) if (name in old.inputs) field.value = old.inputs[name];
  for (const { name, field } of options) if (name in old.options) field.value = old.options[name];
  const added = make_rows("option", "Option value");
  old.added.forEach(([name, value]) => added.add(name, value));
  const interpreters = Object.entries(RUNTIMES).map(([runtime, label]) => {
    const value = old.interpreters[runtime] ?? "";
    const field = element("input", { value, spellcheck: false, placeholder: "Default" });
    return { runtime, field, node: labelled(label, field) };
  });
  const env = make_rows("variable", "Variable value");
  old.env.forEach(([name, value]) => env.add(name, value));
  const inherit = element("input", { value: old.inherit, spellcheck: false, placeholder: "NAME, OTHER_NAME" });
  const scheduler = element(
    "select",
    {},
    ...[["", "As the graph says"], ["in-process", "In process"], ["out-of-process", "Out of process"]].map(
      ([value, label]) => element("option", { value }, label),
    ),
  );
  scheduler.value = old.scheduler;
  const parallel = element("input", { type: "number", min: 1, step: 1, required: true, value: old.parallel });
  form = {
    graph, cook, on_header, needed, key: key_of(graph, needed), inputs, options, added, interpreters, env, inherit,
    scheduler, parallel,
  };
  by_id("settings_fields").replaceChildren(
    ...(inputs.length ? [section("inputs", "Inputs", null, ...inputs.map((item) => item.node))] : []),
    section("options", "Context options", null, ...options.map((item) => item.node), added.node),
    section("graph", "Graph", null, ...make_header(graph, on_header)),
    section(
      "code",
      "Interpreters",
      "Path of the program that runs library nodes. Built-in nodes ignore it.",
      ...interpreters.map((item) => item.node),
    ),
    section(
      "environment",
      "Environment",
      "Saved in the cook file. Set API keys on the server instead.",
      env.node,
      labelled("Pass from the server", inherit, "names only, for library nodes"),
    ),
    section("cook", "Execution", null, labelled("Scheduler", scheduler), labelled("Nodes cooking at once", parallel)),
  );
}

function parse_json(text, name, field) {
  try {
    return JSON.parse(text);
  } catch {
    throw new SettingError(`${name} must be valid JSON.`, field);
  }
}

function read_inputs() {
  const values = {};
  for (const { name, port, optional, field } of form.inputs) {
    const is_text = port.type === "str";
    if (field.value === "") {
      if (!optional) throw new SettingError(`Input ${name} is required.`, field);
      // Emptying a text that has a default is a choice; anything else is not.
      if (!is_text || !port.default) continue;
    }
    values[name] = is_text ? field.value : parse_json(field.value, `Input ${name}`, field);
  }
  return values;
}

/** Return the context options. A missing value is an error only to run. */
function read_options(to_run) {
  const values = {};
  for (const { name, original, field } of form.options) {
    if (original === undefined && field.value === "") {
      if (!to_run) continue;
      throw new SettingError(`Context option ${name} is used by the graph. Give it a value.`, field);
    }
    const is_text = original === undefined || typeof original === "string";
    values[name] = is_text ? field.value : parse_json(field.value, `Context option ${name}`, field);
  }
  for (const row of form.added.rows) {
    const name = row.name.value.trim();
    if (name) values[name] = row.value.value;
    else if (row.value.value) throw new SettingError("A context option has no name.", row.name);
  }
  return values;
}

function read_env() {
  const values = {};
  for (const row of form.env.rows) {
    const name = row.name.value.trim();
    if (!name && !row.value.value) continue;
    if (!VARIABLE_NAME.test(name)) {
      throw new SettingError(`${name || "An empty name"} is not a variable name.`, row.name);
    }
    if (SECRET_NAME.test(name)) {
      throw new SettingError(
        `${name} looks like a secret, and these values are saved in the cook file. ` +
          "Remove it here and set it on the server.",
        row.name,
      );
    }
    values[name] = row.value.value;
  }
  return values;
}

function read_execution() {
  const execution = { ...form.graph.execution, env: read_env() };
  const interpreters = { ...execution.interpreters };
  for (const { runtime, field } of form.interpreters) {
    if (field.value.trim()) interpreters[runtime] = field.value.trim();
    else delete interpreters[runtime];
  }
  execution.interpreters = interpreters;
  const names = form.inherit.value.split(/[\s,]+/).filter(Boolean);
  if (names.length) execution.inherit_env = names;
  else delete execution.inherit_env;
  return execution;
}

/**
 * Return the body of `POST /runs`.
 *
 * Throws a SettingError if a field cannot be used.
 */
export function read_settings() {
  const inputs = read_inputs();
  const context_options = read_options(true);
  const graph = { ...form.graph, execution: read_execution() };
  return {
    graph,
    inputs,
    context_options,
    scheduler: form.scheduler.value || null,
    max_parallel: Number(form.parallel.value),
  };
}

/** Return the graph to save, with the settings that belong to its file. */
export function graph_to_save() {
  return { ...form.graph, context_options: read_options(false), execution: read_execution() };
}
