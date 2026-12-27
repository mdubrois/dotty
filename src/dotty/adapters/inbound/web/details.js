/** The panel that shows one node: status, time, result, inputs and logs. */

import { by_id, copy_button, element, icon, icon_button, port_label, value_text, zone } from "./dom.js";
import { colored, log_tokens, python_tokens } from "./highlight.js";
import { MAX_ITEMS } from "./run.js";

const LONG_TEXT = 20000;

/** Return the name of a value: its label, then its technical name and type. */
function value_title(name, port) {
  const note = [name, port?.type, port?.description].filter(Boolean).join(", ");
  return element("div", {}, element("h4", {}, port_label(name, port)), element("small", {}, note));
}

function is_conversation(value) {
  return Array.isArray(value) && value.length > 0 && value.every((item) => item?.role && "content" in item);
}

/** Return what a model thought, and say which parts only its provider can read. */
function reasoning_text(details) {
  const parts = (details ?? []).map((item) => {
    if (item.type === "reasoning.server_tool_call") return `${item.tool_name}(${item.arguments})\n`;
    return item.text ?? item.summary ?? "";
  });
  const hidden = (details ?? []).some((item) => item.data || item.signature);
  const note = hidden ? "Part of it is encrypted by the provider. The next model call gets it unchanged." : "";
  return [parts.join("").trim(), note].filter(Boolean).join("\n\n");
}

/** Return the messages of a conversation, as people read them. */
function conversation_node(messages) {
  const rows = messages.map((message) => {
    const reasoning = reasoning_text(message.reasoning_details);
    const calls = (message.tool_calls ?? []).map((call) => `${call.name}(${call.arguments})`).join("\n");
    return element("li", { "data-role": message.role },
      element("strong", {}, port_label(message.role, null)),
      reasoning ? element("p", { className: "reasoning" }, element("span", {}, "Reasoning"), reasoning) : null,
      message.content ? element("p", {}, message.content) : null,
      calls ? element("p", { className: "calls" }, element("span", {}, "Calls"), calls) : null,
    );
  });
  return element("ol", { className: "conversation", tabIndex: 0 }, ...rows);
}

function value_node(name, value, port, is_python = false) {
  const text = value_text(value);
  const short = text.length > LONG_TEXT;
  const talk = is_conversation(value);
  const cut = short ? `${text.slice(0, LONG_TEXT)}…` : text;
  const content = talk ? conversation_node(value)
    : element("pre", {}, ...(is_python ? colored(python_tokens(cut)) : [cut]));
  const more = short && !talk
    ? element("button", {
        type: "button",
        className: "quiet",
        on_click: () => {
          content.textContent = text;
          more.remove();
        },
      }, "Show all")
    : null;
  const head = element("div", { className: "value_head" }, value_title(name, port), copy_button(`Copy ${name}`, text));
  return element("div", { className: "value" }, head, content, more);
}

function part(icon_name, title, ...children) {
  const shown = children.filter(Boolean);
  if (!shown.length) return null;
  return zone("h3", icon_name, title, ...shown);
}

/** Return values. The one named `code` is shown as Python. */
function values_part(icon_name, title, values, ports, code = "") {
  return part(icon_name, title, ...Object.entries(values).map(([name, value]) =>
    value_node(name, value, ports?.[name], name === code)));
}

/** Return every output of a node, with its value once there is one. */
function outputs_part({ outputs, ports, missing }) {
  const names = [...new Set([...Object.keys(ports ?? {}), ...Object.keys(outputs)])];
  const rows = names.map((name) => {
    if (name in outputs) return value_node(name, outputs[name], ports?.[name]);
    const reason = missing ? element("p", { className: "hint" }, missing) : null;
    return element("div", { className: "value" }, value_title(name, ports[name]), reason);
  });
  return part("outputs", "Outputs", ...rows);
}

function facts_part(facts) {
  const rows = facts
    .filter(([, value]) => value)
    .flatMap(([name, value]) => [element("dt", {}, name), element("dd", {}, value)]);
  return element("dl", {}, ...rows);
}

function children_part(children, on_child) {
  const rows = children.map((child) =>
    element(
      "button",
      { type: "button", className: "child", "data-status": child.status, on_click: () => on_child(child.path) },
      element("span", { className: "name" }, child.path.split("/").at(-1)),
      element("span", { className: "status" }, child.label),
      element("span", { className: "time" }, child.time),
    ),
  );
  return part("inside", "Inside", ...rows);
}

function log_part(logs) {
  const lines = logs.map((item) => `${item.level}: ${item.message}`).join("\n");
  return part("logs", "Logs", lines ? element("pre", {}, ...colored(log_tokens(lines))) : null);
}

let is_log_open = false;

/** Return the log of a failure, collapsed until it is opened. It then stays open. */
function failure_part(text) {
  const summary = element("summary", { className: "topic" }, icon("logs"), "Log");
  const log = element("details", { open: is_log_open }, summary, element("pre", { tabIndex: 0 }, ...colored(log_tokens(text))));
  log.addEventListener("toggle", () => (is_log_open = log.open));
  return element("section", { className: "zone failure_log", "data-zone": "logs" },
    log, copy_button("Copy the log", text));
}

let shown = "";

/** Hide the panel. */
export function hide_details() {
  shown = "";
  by_id("details").hidden = true;
}

/**
 * Show a node. It is only drawn again when something changed, so that text can
 * be selected while the rest of the graph cooks. `data.fields` are the elements that
 * change the node; pass the same array to keep them. Those that remove something
 * come after the results.
 */
export function show_details(data, { on_close, on_open, on_child }) {
  const { time, fields: data_fields, ...rest } = data;
  const panel = by_id("details");
  if (!panel.children.length) {
    panel.append(...["info", "editor", "results", "last", "about"].map((name) => element("div", { className: name })));
  }
  const [info, editor, results, last, about] = panel.children;
  // The fields stay in the page while results change, to keep what is typed.
  if (data_fields !== editor.fields) {
    editor.fields = data_fields;
    const is_last = (field) => field.classList.contains("danger");
    editor.replaceChildren(...data_fields.filter((field) => !is_last(field)));
    last.replaceChildren(...data_fields.filter(is_last));
  }
  const time_field = panel.querySelector(".node_time");
  const key = JSON.stringify([rest, data_fields.length > 0]);
  if (key === shown && time_field) {
    if (time_field.textContent !== time) time_field.textContent = time;
    return;
  }
  const top = panel.dataset.path === data.path ? panel.scrollTop : 0;
  shown = key;
  panel.dataset.path = data.path;
  panel.hidden = false;
  const head = element(
    "div",
    { className: "details_head" },
    element("h2", {}, data.title),
    icon_button("close", "Close", on_close),
  );
  const state = element(
    "p",
    { className: "state", "data-status": data.status },
    element("span", { className: "status" }, data.label || "Not cooked yet"),
    element("span", { className: "time node_time" }, time),
  );
  const cut = data.truncated ? `Showing the first ${MAX_ITEMS} iterations.` : null;
  info.replaceChildren(
    ...[
      head,
      data.description ? element("p", {}, data.description) : null,
      state,
      data.can_open
        ? element("button", { type: "button", on_click: on_open }, "Open this graph")
        : null,
      data.error ? part("error", "Error", element("pre", { className: "error" }, data.error)) : null,
      data.failure ? failure_part(data.failure) : null,
      data_fields.length ? null : values_part("inputs", "Inputs set in the graph", data.inputs, null, data.code),
    ].filter(Boolean),
  );
  results.replaceChildren(
    ...[
      data.is_node ? outputs_part(data) : values_part(data.icon, "Values", data.outputs, data.ports),
      cut ? element("p", { className: "hint" }, cut) : null,
      children_part(data.children, on_child),
      data.failure ? null : log_part(data.logs),
    ].filter(Boolean),
  );
  about.replaceChildren(
    ...[
      values_part("cook", "Execution set on this node", data.execution),
      data.facts.length ? part("about", "About", facts_part(data.facts)) : null,
    ].filter(Boolean),
  );
  panel.scrollTop = top;
}
