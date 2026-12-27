/** Turns the body of a graph into placed cards and links. No DOM here. */

export const CARD_WIDTH = 248;
export const HEADER_HEIGHT = 62;
export const PORT_HEIGHT = 20;
const PREVIEW_HEIGHT = 66;
const GAP_X = 88;
const GAP_Y = 30;
const SWEEPS = 12;
/** The port that stands for a new port of the graph itself. */
const NEW_PORT = "+";

/** Split `node.outputs.port`. */
export function parse_ref(reference) {
  const [name, side, port] = String(reference).split(".");
  return { name, side, port };
}

/** Return the port that really provides a value, following forwards. */
export function follow(body, reference) {
  let ref = parse_ref(reference);
  for (let step = 0; step < 100; step += 1) {
    const node = (body.nodes ?? []).find((item) => item.name === ref.name);
    const next = node?.forwards?.[ref.port];
    if (!next || ref.side !== "outputs") break;
    ref = parse_ref(next);
  }
  return ref;
}

function card_id(ref) {
  return ref.name === "graph" ? `graph.${ref.side}` : ref.name;
}

/** Make the cards. The ports of a node are those in `ports`, and those of its edges. */
function make_cards(body, ports) {
  const cards = new Map();
  const add = (id, kind, node, inputs, outputs) =>
    cards.set(id, { id, kind, node, known: ports.get(id), inputs: new Set(inputs), outputs: new Set(outputs) });
  add("graph.inputs", "inputs", null, [], [...Object.keys(body.inputs ?? {}), NEW_PORT]);
  cards.get("graph.inputs").known = { outputs: body.inputs };
  for (const node of body.nodes ?? []) {
    add(node.name, "node", node, [], Object.keys(ports.get(node.name)?.outputs ?? {}));
  }
  add("graph.outputs", "outputs", null, [...Object.keys(body.outputs ?? {}), NEW_PORT], []);
  cards.get("graph.outputs").known = { inputs: body.outputs };
  return cards;
}

/** Choose the inputs that a card shows: all of them, or those that matter. */
function choose_inputs(card, expanded) {
  const known = Object.entries(card.known?.inputs ?? {});
  const all = new Set([...known.map(([name]) => name), ...card.inputs]);
  const shown = [...all].filter((name) => card.inputs.has(name) || card.known.inputs[name].required);
  card.hidden = all.size - shown.length;
  card.expanded = expanded;
  card.inputs = expanded ? all : new Set(shown);
}

/** Tell whether links lead from a card to another one. */
function reaches(links, start, end) {
  const seen = new Set([start]);
  for (const card of seen) {
    for (const link of links) if (link.from === card) seen.add(link.to);
  }
  return seen.has(end);
}

function make_links(body, cards) {
  const links = [];
  for (const edge of body.edges ?? []) {
    if (edge.replaced_by) continue;
    const source = follow(body, edge.source);
    const target = parse_ref(edge.target);
    const from = cards.get(card_id(source));
    const to = cards.get(card_id(target));
    if (!from || !to || from === to) continue;
    from.outputs.add(source.port);
    to.inputs.add(target.port);
    links.push({ edge, from, to, source_port: source.port, target_port: target.port });
  }
  for (const to of cards.values()) {
    const from = cards.get(to.node?.generated_by?.split("/").at(-1));
    if (from && from !== to && !reaches(links, to, from)) links.push({ from, to, added: true });
  }
  return links;
}

/** Put each card one column after the last card it depends on. */
function rank_cards(cards, links) {
  const before = new Map([...cards.values()].map((card) => [card, []]));
  for (const link of links) before.get(link.to).push(link.from);
  const visiting = new Set();
  const rank = (card) => {
    if (card.rank !== undefined) return card.rank;
    if (visiting.has(card)) return 0;
    visiting.add(card);
    card.rank = Math.max(0, ...before.get(card).map((item) => rank(item) + 1));
    return card.rank;
  };
  for (const card of cards.values()) rank(card);
  const outputs = cards.get("graph.outputs");
  if (outputs) {
    const last = Math.max(...[...cards.values()].map((card) => card.rank));
    // An empty graph has room for nodes between its inputs and its outputs.
    outputs.rank = last || (cards.size > 2 ? 1 : 3);
  }
  for (const card of cards.values()) {
    if (card.kind !== "node" || before.get(card).length) continue;
    const after = links.filter((link) => link.from === card).map((link) => link.to.rank);
    if (after.length) card.rank = Math.max(0, Math.min(...after) - 1);
  }
}

/** Fill the columns. Long links get an empty slot in each column they cross. */
function make_columns(cards, links) {
  const columns = [];
  const put = (item) => (columns[item.rank] ??= []).push(item);
  for (const card of cards.values()) {
    const rows = Math.max(card.inputs.size + (card.hidden ? 1 : 0), card.outputs.size);
    card.height = HEADER_HEIGHT + rows * PORT_HEIGHT;
    card.height += card.kind === "inputs" ? 10 : PREVIEW_HEIGHT;
    card.near = [];
    put(card);
  }
  for (const link of links) {
    link.slots = [];
    let previous = link.from;
    for (let rank = link.from.rank + 1; rank < link.to.rank; rank += 1) {
      const slot = { rank, height: 8, near: [previous] };
      previous.near.push(slot);
      link.slots.push(slot);
      put(slot);
      previous = slot;
    }
    previous.near.push(link.to);
    link.to.near.push(previous);
  }
  return Array.from(columns, (column) => column ?? []);
}

const centre = (item) => item.y + item.height / 2;

/** Return the average height of the neighbours of an item on one side. */
function wanted(item, side) {
  const near = item.near.filter((other) => Math.sign(other.rank - item.rank) === side);
  if (!near.length) return centre(item);
  return near.reduce((sum, other) => sum + centre(other), 0) / near.length;
}

/** Sort a column by goals, with the cards of a group next to each other. */
function sort_column(column, goals) {
  const sums = new Map();
  for (const item of column) {
    if (item.group === undefined) continue;
    const [sum, count] = sums.get(item.group) ?? [0, 0];
    sums.set(item.group, [sum + goals.get(item), count + 1]);
  }
  const key = (item) => (sums.has(item.group) ? sums.get(item.group)[0] / sums.get(item.group)[1] : goals.get(item));
  column.sort((a, b) => key(a) - key(b) || (a.group ?? -1) - (b.group ?? -1) || goals.get(a) - goals.get(b));
}

function place(columns) {
  for (const column of columns) {
    let y = 0;
    for (const item of column) {
      item.y = y;
      y += item.height + GAP_Y;
    }
  }
  for (let sweep = 0; sweep < SWEEPS; sweep += 1) {
    const side = sweep % 2 ? 1 : -1;
    const ordered = side < 0 ? columns : [...columns].reverse();
    for (const column of ordered) {
      if (!column.length) continue;
      const goals = new Map(column.map((item) => [item, wanted(item, side)]));
      sort_column(column, goals);
      let bottom = -Infinity;
      let drift = 0;
      for (const item of column) {
        const goal = goals.get(item) - item.height / 2;
        item.y = Math.max(goal, bottom);
        bottom = item.y + item.height + GAP_Y;
        drift += item.y - goal;
      }
      for (const item of column) item.y -= drift / column.length;
    }
  }
}

/** Return where a port is. Without a port, it is in the header. */
export function anchor(card, side, port) {
  const row = port === undefined ? -2 : [...card[side]].indexOf(port);
  return {
    x: card.x + (side === "outputs" ? CARD_WIDTH : 0),
    y: card.y + HEADER_HEIGHT + (row + 0.5) * PORT_HEIGHT,
  };
}

/** Put a card where a person wants it. Its links must be routed again. */
export function move_card(card, { x, y }) {
  Object.assign(card, { x, y, moved: true });
}

/** Set the points that a link goes through. */
export function route(link) {
  link.points = [anchor(link.from, "outputs", link.source_port)];
  // The empty slots are only right between cards that are still in place.
  for (const slot of link.from.moved || link.to.moved ? [] : link.slots) {
    link.points.push({ x: slot.x, y: centre(slot) });
    link.points.push({ x: slot.x + CARD_WIDTH, y: centre(slot) });
  }
  link.points.push(anchor(link.to, "inputs", link.target_port));
}

/** Put a generated card after its generator, below the cards already there. */
function place_generated(card, cards) {
  const owner = cards.get(card.node.generated_by.split("/").at(-1));
  if (!owner?.moved) return;
  const others = [...cards.values()].filter((item) => item !== card && item.moved);
  const x = owner.x + CARD_WIDTH + GAP_X;
  let y = owner.y;
  const covers = (item) =>
    Math.abs(item.x - x) < CARD_WIDTH && item.y < y + card.height && y < item.y + item.height;
  for (let other = others.find(covers); other; other = others.find(covers)) {
    y = other.y + other.height + GAP_Y;
  }
  move_card(card, { x, y });
}

/**
 * Lay out the body of a graph.
 *
 * `places` has the positions chosen by a person, `ports` the ports that the
 * server gave, and `expanded` the cards that show all their inputs, all by card
 * id. The cards of each of the `groups` stay close. Returns the cards and the links, with their positions.
 */
export function lay_out(body, { places, ports, expanded, groups = [] }) {
  const cards = make_cards(body, ports);
  const links = make_links(body, cards);
  for (const card of cards.values()) {
    if (card.kind === "node") choose_inputs(card, expanded.has(card.id));
  }
  groups.forEach((group, index) => {
    for (const name of group.nodes) if (cards.has(name)) cards.get(name).group = index;
  });
  rank_cards(cards, links);
  const columns = make_columns(cards, links);
  place(columns);
  const items = columns.flat();
  const top = Math.min(...items.map((item) => item.y));
  for (const item of items) {
    item.x = item.rank * (CARD_WIDTH + GAP_X);
    item.y -= top;
  }
  for (const card of cards.values()) {
    const place = places.get(card.id);
    if (place) move_card(card, place);
  }
  for (const card of cards.values()) {
    if (card.node?.generated_by && !card.moved) place_generated(card, cards);
  }
  for (const link of links) route(link);
  return { cards: [...cards.values()], links };
}

/** Return the SVG path of a link: a spline that leaves and enters flat. */
export function strand_path(points) {
  let path = `M ${points[0].x} ${points[0].y}`;
  for (let index = 1; index < points.length; index += 1) {
    const [a, b] = [points[index - 1], points[index]];
    const bend = Math.max(36, Math.abs(b.x - a.x) / 2);
    path += ` C ${a.x + bend} ${a.y} ${b.x - bend} ${b.y} ${b.x} ${b.y}`;
  }
  return path;
}
