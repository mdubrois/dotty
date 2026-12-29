/** Draws one level of the graph, and lets people move its cards, pan and zoom. */

import { by_id, element, icon_button, port_label } from "./dom.js";
import { CARD_WIDTH, anchor, lay_out, move_card, route, strand_path } from "./layout.js";

const SVG = "http://www.w3.org/2000/svg";
const MARGIN = 48;
const view = { x: 0, y: 0, scale: 1 };
const DRAG_START = 4;
/** Room between a group and its cards, and for its name. */
const GROUP_PAD = 16;
const GROUP_HEAD = 30;
let drawn = { cards: [], links: [], groups: [] };
/** Colors of the cards, by card id. */
let colors = new Map();
/** Positions chosen by dragging, by card id. The caller keeps them. */
let places = new Map();
/** What the pointer is dragging: the canvas, or a card if it has an `id`. */
let drag = null;
/** What the page does when people act on the graph. */
let handlers = {};

function apply_view() {
  by_id("world").style.transform = `translate(${view.x}px, ${view.y}px) scale(${view.scale})`;
}

/** Zoom, keeping a point of the canvas where it is. */
function zoom(factor, x, y) {
  const scale = Math.min(2, Math.max(0.15, view.scale * factor));
  view.x = x - ((x - view.x) * scale) / view.scale;
  view.y = y - ((y - view.y) * scale) / view.scale;
  view.scale = scale;
  apply_view();
}

/** Return what part of the graph is on the screen, for `show_view`. */
export const view_now = () => ({ ...view });

/** Show the part of the graph that `view_now` returned. */
export function show_view(kept) {
  Object.assign(view, kept);
  apply_view();
}

/** Put a point of the graph in the middle of the canvas. */
function centre_on(x, y, scale) {
  const { clientWidth: width, clientHeight: height } = by_id("canvas");
  Object.assign(view, { x: width / 2 - x * scale, y: height / 2 - y * scale, scale });
  apply_view();
}

/** Return the rectangle that holds everything drawn, or null if nothing is. */
export function drawn_bounds() {
  if (!drawn.cards.length) return null;
  const strands = [...by_id("strands").children].map((path) => path.getBBox());
  const frames = drawn.groups.map(({ element: node }) =>
    ({ x: node.offsetLeft, y: node.offsetTop, width: node.offsetWidth, height: node.offsetHeight }));
  const cards = drawn.cards.map((card) => ({ x: card.x, y: card.y, width: CARD_WIDTH, height: card.height }));
  const boxes = [...cards, ...frames, ...strands];
  return {
    left: Math.min(...boxes.map((box) => box.x)),
    top: Math.min(...boxes.map((box) => box.y)),
    right: Math.max(...boxes.map((box) => box.x + box.width)),
    bottom: Math.max(...boxes.map((box) => box.y + box.height)),
  };
}

/** Show the whole level, or its start if it would be too small to read. */
export function fit(smallest = 0.15) {
  const { clientWidth: width, clientHeight: height } = by_id("canvas");
  const bounds = drawn_bounds();
  if (!bounds || !width) return;
  const { left, right, top, bottom } = bounds;
  const across = (width - 2 * MARGIN) / (right - left);
  const down = (height - 2 * MARGIN) / (bottom - top);
  const scale = Math.max(smallest, Math.min(1, across, down));
  centre_on((left + right) / 2, (top + bottom) / 2, scale);
  if (across < scale) view.x = MARGIN / 2 - left * scale;
  apply_view();
}

/** Show one card in the middle, at a readable size, or everything without it. */
export function focus_card(id) {
  const card = drawn.cards.find((item) => item.id === id);
  if (!card) fit();
  else centre_on(card.x + CARD_WIDTH / 2, card.y + card.height / 2, Math.max(1, view.scale));
}

/** Change the page around the canvas without moving the graph on the screen. */
export function keep_in_place(change) {
  const left = () => by_id("canvas").getBoundingClientRect().left;
  const before = left();
  change();
  view.x += before - left();
  apply_view();
}

/** Return a place of the screen as a place in the graph. */
export function to_world(client_x, client_y) {
  const box = by_id("canvas").getBoundingClientRect();
  return { x: (client_x - box.left - view.x) / view.scale, y: (client_y - box.top - view.y) / view.scale };
}

/** Return the middle of the canvas as a place in the graph. */
export function world_centre() {
  const box = by_id("canvas").getBoundingClientRect();
  return to_world(box.left + box.width / 2, box.top + box.height / 2);
}

/** Keep every card where it is, whatever is added to the graph. */
export function pin_cards() {
  for (const card of drawn.cards) places.set(card.id, { x: card.x, y: card.y });
}

function ports_node(card) {
  const port_node = (name, side) => {
    const known = card.known?.[side]?.[name];
    const label = name === "+" ? `new ${side.slice(0, -1) === "input" ? "output" : "input"}` : port_label(name, known);
    const type = known ? `${name}: ${known.type}` : label;
    return element("span", { className: name === "+" ? "port_name new" : "port_name", title: type, "data-port": name, "data-side": side }, label);
  };
  const side = (names, kind, name) =>
    element("div", { className: kind }, ...[...names].map((port) => port_node(port, name)));
  const inputs = side(card.inputs, "ins", "inputs");
  if (card.hidden) {
    const label = card.expanded ? "fewer inputs" : `${card.hidden} more`;
    const toggle = (event) => {
      event.stopPropagation();
      handlers.on_expand(card);
    };
    inputs.append(element("button", { type: "button", className: "quiet more", on_click: toggle }, label));
  }
  return element("div", { className: "ports" }, inputs, side(card.outputs, "outs", "outputs"));
}

function card_node(card) {
  const title = card.kind === "node" ? card.node.name : `Graph ${card.kind}`;
  card.type_text = card.node?.type ?? "";
  card.parts = {
    status: element("span", { className: "status" }),
    time: element("span", { className: "time" }),
    preview: element("div", { className: "preview" }),
  };
  const type = card.node ? element("span", { className: "type" }, card.type_text) : null;
  const line = element("div", { className: "line" }, type, card.parts.status, card.parts.time);
  const cook = card.kind === "node"
    ? icon_button("cook", `Cook ${title}`, (event) => {
        event.stopPropagation();
        handlers.on_cook(card);
      })
    : null;
  cook?.classList.add("cook");
  cook?.addEventListener("dblclick", (event) => event.stopPropagation());
  card.parts.cook = cook;
  const node = element(
    "div",
    {
      className: `card ${card.kind}${card.node?.generated_by ? " generated" : ""}`,
      role: "button",
      tabIndex: 0,
      on_click: (event) => {
        if (drag?.moved) return;
        if (card.kind === "node" && (event.shiftKey || event.metaKey)) handlers.on_pick(card);
        else handlers.on_select(card);
      },
      on_dblclick: () => card.node?.body && handlers.on_open(card),
      on_contextmenu: (event) => {
        if (card.kind !== "node") return;
        event.preventDefault();
        handlers.on_menu(card, event.clientX, event.clientY);
      },
      on_keydown: (event) => {
        if (event.target !== event.currentTarget || !["Enter", " "].includes(event.key)) return;
        event.preventDefault();
        handlers.on_select(card);
      },
    },
    element("div", { className: "name", title }, title),
    cook,
    line,
    ports_node(card),
    card.kind === "inputs" ? null : card.parts.preview,
  );
  Object.assign(node.style, {
    left: `${card.x}px`,
    top: `${card.y}px`,
    width: `${CARD_WIDTH}px`,
    height: `${card.height}px`,
  });
  if (card.kind === "node") node.style.setProperty("--node", colors.get(card.id));
  return node;
}

function group_node(group, index) {
  const select = () => drag?.moved || handlers.on_select_group(index);
  const name = element("button", { type: "button", className: "group_name", on_click: select }, group.name);
  // The name is also a handle to drag the group.
  const node = element(
    "div",
    {
      className: "group",
      title: group.description ?? "",
      on_click: (event) => event.target === event.currentTarget && select(),
      on_contextmenu: (event) => {
        event.preventDefault();
        event.stopPropagation();
        handlers.on_group_menu(index, event.clientX, event.clientY);
      },
    },
    name,
  );
  node.dataset.group = index;
  if (group.color) node.style.setProperty("--node", group.color);
  return node;
}

/** Put each group around its cards. */
function place_groups() {
  for (const { element: node, cards } of drawn.groups) {
    const left = Math.min(...cards.map((card) => card.x)) - GROUP_PAD;
    const top = Math.min(...cards.map((card) => card.y)) - GROUP_HEAD - GROUP_PAD / 2;
    const right = Math.max(...cards.map((card) => card.x)) + CARD_WIDTH + GROUP_PAD;
    const bottom = Math.max(...cards.map((card) => card.y + card.height)) + GROUP_PAD;
    Object.assign(node.style, {
      left: `${left}px`, top: `${top}px`, width: `${right - left}px`, height: `${bottom - top}px`,
    });
  }
}

function strand(name) {
  const path = document.createElementNS(SVG, "path");
  path.setAttribute("class", name);
  return path;
}

function shape(link) {
  const path = strand_path(link.points);
  link.element.setAttribute("d", path);
  link.grip.setAttribute("d", path);
}

/** Draw no graph. */
export function clear() {
  drawn = { cards: [], links: [], groups: [] };
  for (const id of ["cards", "groups", "strands"]) by_id(id).replaceChildren();
}

/** Stop what the pointer is dragging, before another graph is drawn. */
export function stop_drag() {
  drag?.element?.remove();
  drag = null;
  by_id("select_box").hidden = true;
}

/**
 * Draw the body of a graph.
 *
 * `options` are those of `lay_out`, and the `colors` of the cards. Cards that are
 * dragged change `places`. `actions` has `on_select`, `on_pick`, `on_box`,
 * `on_open`, `on_cook`, `on_expand`, `on_menu`, `on_select_edge`, `on_connect`,
 * `on_select_group`, `on_group_menu` and `on_moved`, after cards were dragged. `on_menu` receives no card for the
 * background.
 */
export function draw(body, options, actions) {
  places = options.places;
  handlers = actions;
  colors = options.colors;
  drawn = lay_out(body, options);
  for (const card of drawn.cards) card.element = card_node(card);
  by_id("cards").replaceChildren(...drawn.cards.map((card) => card.element));
  drawn.groups = (options.groups ?? []).map((group, index) => ({
    index,
    element: group_node(group, index),
    cards: drawn.cards.filter((card) => card.kind === "node" && group.nodes.includes(card.id)),
  })).filter((group) => group.cards.length);
  by_id("groups").replaceChildren(...drawn.groups.map((group) => group.element));
  place_groups();
  for (const link of drawn.links) {
    link.element = strand("strand raw");
    // A wider strand that cannot be seen, because the other is hard to click.
    link.grip = strand("grip");
    link.grip.addEventListener("click", () => drag?.moved || link.added || handlers.on_select_edge(link.edge));
    shape(link);
  }
  by_id("strands").replaceChildren(...drawn.links.flatMap((link) => [link.element, link.grip]));
}

/**
 * Update the cards and the strands in place.
 *
 * `describe(card)` returns the `status`, `label`, `time` and `preview` of a card,
 * and whether it `can_cook`. `selected` is a set of card ids.
 */
export function update(describe, selected, edge, group) {
  const states = new Map(drawn.cards.map((card) => [card, describe(card)]));
  for (const [card, state] of states) {
    const { element: node, parts } = card;
    node.dataset.status = state.status;
    node.classList.toggle("selected", selected.has(card.id));
    node.setAttribute("aria-pressed", selected.has(card.id));
    if (parts.cook) parts.cook.disabled = !state.can_cook;
    for (const [name, text] of [["status", state.label], ["time", state.time], ["preview", state.preview]]) {
      if (parts[name].textContent !== text) parts[name].textContent = text;
    }
  }
  for (const item of drawn.groups) item.element.classList.toggle("selected", item.index === group);
  for (const link of drawn.links) {
    const cooked = states.get(link.from).status === "cooked";
    const flowing = cooked && states.get(link.to).status === "cooking";
    const state = link.added ? "added" : flowing ? "flowing" : cooked ? "cooked" : "raw";
    const chosen = edge && link.edge?.source === edge.source && link.edge?.target === edge.target;
    const name = `strand ${state}${chosen ? " chosen" : ""}`;
    if (link.element.getAttribute("class") !== name) link.element.setAttribute("class", name);
  }
}

/** Bring a card into view, by its id. */
export function reveal(id) {
  const card = drawn.cards.find((item) => item.id === id)?.element;
  if (!card) return;
  const canvas = by_id("canvas");
  canvas.scrollTo(0, 0);
  const [box, frame] = [card.getBoundingClientRect(), canvas.getBoundingClientRect()];
  const shift = (start, end, low, high) =>
    start < low ? low - start + 16 : end > high ? high - end - 16 : 0;
  view.x += shift(box.left, box.right, frame.left, frame.right);
  view.y += shift(box.top, box.bottom, frame.top, frame.bottom);
  apply_view();
}

function drag_card(id, x, y) {
  const card = drawn.cards.find((item) => item.id === id);
  if (!card) return;
  move_card(card, { x, y });
  places.set(id, { x, y });
  Object.assign(card.element.style, { left: `${x}px`, top: `${y}px` });
  for (const link of drawn.links) {
    if (link.from !== card && link.to !== card) continue;
    route(link);
    shape(link);
  }
}

function port_at(event) {
  const target = document.elementFromPoint(event.clientX, event.clientY);
  const node = target?.closest("[data-port]");
  const card = drawn.cards.find((item) => item.element.contains(target));
  return { card, side: node?.dataset.side, port: node?.dataset.port };
}

/** Draw the strand that follows the pointer from a port. */
function pull_strand(event) {
  const start = anchor(drag.card, drag.side, drag.port);
  const end = to_world(event.clientX, event.clientY);
  const points = drag.side === "outputs" ? [start, end] : [end, start];
  if (!drag.element) {
    drag.element = strand("strand pulled");
    by_id("strands").append(drag.element);
  }
  drag.element.setAttribute("d", strand_path(points));
}

/** Connect the port where the drag began to the one where it ends. */
function drop_strand(event) {
  drag.element?.remove();
  const end = port_at(event);
  if (!end.card || end.card === drag.card) return;
  if (end.port === undefined || end.side === drag.side) {
    if (end.card.hidden && !end.card.expanded) handlers.on_expand(end.card);
    return;
  }
  const ends = drag.side === "outputs" ? [drag, end] : [end, drag];
  handlers.on_connect(...ends.map(({ card, side, port }) => ({ card, side, port })));
}

function start_drag(event) {
  // A click may follow the end of a drag: it is only over at the next press.
  drag = null;
  // On a Mac, a click with Ctrl is a right click.
  const skipped = "button:not(.group_name), select, .drop_hint, .problems, .cook_path";
  if (event.button !== 0 || event.ctrlKey || event.target.closest(skipped)) return;
  const card = drawn.cards.find((item) => item.element.contains(event.target));
  const port = event.target.closest("[data-port]");
  if (port) {
    const { port: name, side } = port.dataset;
    drag = { card, side, port: name, start_x: event.clientX, start_y: event.clientY, active: true };
    return;
  }
  drag = { start_x: event.clientX, start_y: event.clientY, active: true };
  if (event.shiftKey && !card) {
    drag.box = true;
    return;
  }
  const moved = cards_to_move(card, event.target.closest(".group"));
  if (moved.length) drag.items = moved.map(({ id, x, y }) => ({ id, x, y }));
  else Object.assign(drag, { x: view.x, y: view.y });
}

/** Return the cards that follow a drag: a card, the selected ones, or a group. */
function cards_to_move(card, frame) {
  if (card) {
    const selected = card.element.classList.contains("selected");
    return selected ? drawn.cards.filter((item) => item.element.classList.contains("selected")) : [card];
  }
  return drawn.groups.find((group) => group.index === Number(frame?.dataset.group))?.cards ?? [];
}

/** Return the rectangle of a drag, in the pixels of the screen. */
function box_of(event) {
  return {
    left: Math.min(drag.start_x, event.clientX), right: Math.max(drag.start_x, event.clientX),
    top: Math.min(drag.start_y, event.clientY), bottom: Math.max(drag.start_y, event.clientY),
  };
}

function draw_box(event) {
  const box = box_of(event);
  const canvas = by_id("canvas").getBoundingClientRect();
  Object.assign(by_id("select_box").style, {
    left: `${box.left - canvas.left}px`, top: `${box.top - canvas.top}px`,
    width: `${box.right - box.left}px`, height: `${box.bottom - box.top}px`,
  });
  by_id("select_box").hidden = false;
}

/** Return the ids of the node cards that the rectangle touches. */
function cards_in_box(event) {
  const box = box_of(event);
  return drawn.cards.filter((card) => {
    const own = card.element.getBoundingClientRect();
    const touches = own.left < box.right && own.right > box.left && own.top < box.bottom && own.bottom > box.top;
    return card.kind === "node" && touches;
  }).map((card) => card.id);
}

function continue_drag(event) {
  if (!drag?.active) return;
  const [across, down] = [event.clientX - drag.start_x, event.clientY - drag.start_y];
  if (!drag.moved) {
    if (Math.hypot(across, down) < DRAG_START) return;
    drag.moved = true;
    by_id("canvas").setPointerCapture(event.pointerId);
  }
  if (drag.port !== undefined) {
    pull_strand(event);
    return;
  }
  if (drag.box) {
    draw_box(event);
    return;
  }
  if (drag.items) {
    for (const item of drag.items) drag_card(item.id, item.x + across / view.scale, item.y + down / view.scale);
    place_groups();
    return;
  }
  Object.assign(view, { x: drag.x + across, y: drag.y + down });
  apply_view();
}

function end_drag(event) {
  if (!drag?.active) return;
  drag.active = false;
  by_id("select_box").hidden = true;
  if (drag.box && drag.moved && event.type === "pointerup") handlers.on_box(cards_in_box(event));
  if (drag.items && drag.moved) handlers.on_moved();
  if (drag.port === undefined || !drag.moved) return;
  if (event.type === "pointerup") drop_strand(event);
  else drag.element?.remove();
}

function on_wheel(event) {
  if (!drawn.cards.length || event.target.closest(".problems")) return;
  event.preventDefault();
  const box = by_id("canvas").getBoundingClientRect();
  const lines = event.deltaMode === WheelEvent.DOM_DELTA_LINE ? 33 : 1;
  const delta = Math.max(-100, Math.min(100, event.deltaY * lines));
  // Browsers send a pinch on a trackpad as a small wheel move with Ctrl.
  const speed = event.ctrlKey ? 100 : 400;
  zoom(Math.exp(-delta / speed), event.clientX - box.left, event.clientY - box.top);
}

/** Open the menu of the background. Cards have their own. */
function on_background_menu(event) {
  if (!drawn.cards.length || event.target.closest(".card, .problems, button, input, textarea")) return;
  event.preventDefault();
  handlers.on_menu(null, event.clientX, event.clientY);
}

/** Make the canvas react to the pointer, the wheel and the zoom buttons. */
export function start_canvas() {
  const canvas = by_id("canvas");
  canvas.addEventListener("pointerdown", start_drag);
  canvas.addEventListener("pointermove", continue_drag);
  canvas.addEventListener("pointerup", end_drag);
  canvas.addEventListener("pointercancel", end_drag);
  canvas.addEventListener("wheel", on_wheel, { passive: false });
  canvas.addEventListener("contextmenu", on_background_menu);
  canvas.addEventListener("focusin", (event) => {
    const card = drawn.cards.find((item) => item.element === event.target);
    if (card && event.target.matches(":focus-visible")) reveal(card.id);
  });
  const from_centre = (factor) => zoom(factor, canvas.clientWidth / 2, canvas.clientHeight / 2);
  by_id("zoom_in").addEventListener("click", () => from_centre(1.25));
  by_id("zoom_out").addEventListener("click", () => from_centre(0.8));
  by_id("zoom_fit").addEventListener("click", () => fit());
}
