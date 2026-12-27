/** Small helpers to build the page. Text is always set as text, never as HTML. */

/** Return the element with an id. */
export function by_id(id) {
  return document.getElementById(id);
}

/** Create an element. Properties are set on it, `on_x` ones are listeners. */
export function element(tag, properties = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(properties)) {
    if (name.startsWith("on_")) node.addEventListener(name.slice(3), value);
    else if (name in node && name !== "list") node[name] = value;
    else node.setAttribute(name, value);
  }
  node.append(...children.filter((child) => child !== null && child !== undefined));
  return node;
}

const SVG = "http://www.w3.org/2000/svg";
const ICONS = {
  close: "M4 4 L12 12 M12 4 L4 12",
  group: "M2 5 V2 H5 M11 2 H14 V5 M14 11 V14 H11 M5 14 H2 V11 M5 5 H9 V8 H5 Z M7 8 V11 H11 V7 H9",
  copy: "M6 6 H13 V13 H6 Z M10 6 V3 H3 V10 H6",
  paste: "M5 3 H3 V14 H13 V3 H11 M5.5 1.75 H10.5 V4.5 H5.5 Z",
  up: "M8 13 V3 M4 7 L8 3 L12 7",
  done: "M3 8.5 L6.5 12 L13 4.5",
  cook: "M4.5 3 L12.5 8 L4.5 13 Z",
  remove: "M2.5 4.5 H13.5 M6 4.5 V2.5 H10 V4.5 M4 4.5 L4.8 13.5 H11.2 L12 4.5 M6.7 7 V11 M9.3 7 V11",
  inputs: "M2 8 H10 M7 5 L10 8 L7 11 M10 2.5 H13.5 V13.5 H10",
  outputs: "M6 2.5 H2.5 V13.5 H6 M6 8 H14 M11 5 L14 8 L11 11",
  name: "M2.5 2.5 H8 L13.5 8 L8 13.5 L2.5 8 Z M5.5 5.5 h.01",
  error: "M8 2 L14.5 13.5 H1.5 Z M8 6.5 V9.5 M8 11.5 h.01",
  inside: "M8 2 L14 5 L8 8 L2 5 Z M2 8 L8 11 L14 8 M2 11 L8 14 L14 11",
  logs: "M3 4 H13 M3 8 H13 M3 12 H9",
  about: "M8 1.75 A6.25 6.25 0 1 0 8 14.25 A6.25 6.25 0 1 0 8 1.75 M8 7.5 V11 M8 5 h.01",
  options: "M2 5 H14 M2 11 H14 M6 3 V7 M10 9 V13",
  graph: "M2 3 H6 V7 H2 Z M10 9 H14 V13 H10 Z M6 5 H8 V11 H10",
  code: "M5.5 4 L2 8 L5.5 12 M10.5 4 L14 8 L10.5 12",
  environment: "M2 3 H14 V13 H2 Z M4.5 6 L6.5 8 L4.5 10 M8.5 10 H11.5",
};

/** Return an icon. The button around it needs an `aria-label`. */
export function icon(name) {
  const [image, path] = ["svg", "path"].map((tag) => document.createElementNS(SVG, tag));
  image.setAttribute("viewBox", "0 0 16 16");
  image.setAttribute("class", "icon");
  image.setAttribute("aria-hidden", "true");
  path.setAttribute("d", ICONS[name]);
  image.append(path);
  return image;
}

/** Return the box of a topic. The icon of its heading also sets its color. */
export function zone(tag, icon_name, title, ...children) {
  const heading = element(tag, { className: "topic" }, icon(icon_name), title);
  return element("section", { className: "zone", "data-zone": icon_name }, heading, ...children);
}

/** Return a button that shows only an icon. */
export function icon_button(name, label, on_click) {
  return element(
    "button",
    { type: "button", className: "quiet icon_button", title: label, "aria-label": label, on_click },
    icon(name),
  );
}

/** Return a button that copies a text, and tells for a moment that it did. */
export function copy_button(label, text) {
  const show = (name, title) => {
    button.replaceChildren(icon(name));
    button.title = title;
    button.setAttribute("aria-label", title);
  };
  const button = icon_button("copy", label, async () => {
    try {
      await navigator.clipboard.writeText(text);
      show("done", "Copied");
    } catch (error) {
      show("error", `Not copied: ${error.message}`);
    }
    setTimeout(() => show("copy", label), 1500);
  });
  return button;
}

/** Return the label of a port, made from its name if it declares none. */
export function port_label(name, port) {
  if (port?.label) return port.label;
  const text = name.replaceAll("_", " ").trim();
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** Return a duration for people. */
export function duration_text(ms) {
  if (ms < 1) return "<1 ms";
  if (ms < 1000) return `${Math.round(ms)} ms`;
  if (ms < 60000) return `${(ms / 1000).toFixed(1)} s`;
  const seconds = Math.floor(ms / 1000);
  return `${Math.floor(seconds / 60)} min ${seconds % 60} s`;
}

/** Return a value as text: strings as they are, references described. */
export function value_text(value) {
  if (typeof value === "string") return value;
  if (value && typeof value === "object" && "$ref" in value) {
    return `${value.type}, ${value.count} stored by reference`;
  }
  return JSON.stringify(value, null, 2) ?? "";
}
