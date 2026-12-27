/** What to show of the nodes: their status, time and results. */

import { duration_text, value_text } from "./dom.js";
import { find_node } from "./edits.js";
import {
  current_body, design_node, is_busy, is_iteration, join_path, level_outputs, node_at, state,
} from "./state.js";

const PREVIEW_LENGTH = 240;

export const LABELS = {
  queued: "Queued", cooking: "Cooking", cooked: "Cooked", failed: "Failed",
  skipped: "Skipped", cancelled: "Cancelled", unknown: "Disconnected",
};

export const REASONS = {
  inactive_branch: "This branch was not taken.",
  upstream_failed: "A node before it failed.",
};

export function label_of(info) {
  const label = LABELS[info?.status] ?? "";
  return info?.from_cache ? `${label}, from cache` : label;
}

export function time_of(info) {
  if (info?.timing) return duration_text(info.timing.cook_ms);
  if (info?.status !== "cooking" || !state.run.cooking) return "";
  return duration_text(performance.now() - info.started);
}

export function outputs_of(path, node) {
  const info = state.run?.nodes.get(path);
  if (!info || info.status === "queued") return {};
  if (info.status === "cooking" && !node?.body) return info.chunks;
  if (info.status !== "cooked") return {};
  if (is_iteration(path)) {
    const loop = node_at(path);
    return loop?.body ? state.run.body_outputs(loop.body, path) : {};
  }
  return state.run.outputs_of(node ?? {}, path);
}

/** Return values with the messages that they refer to. */
export function readable(values) {
  return state.run?.with_messages(values) ?? values;
}

/** Return the output worth showing on a card: the first text, else the first one. */
function preview_of(outputs) {
  const values = Object.entries(outputs).filter(([name]) => name !== "usage");
  const found = values.find(([, value]) => typeof value === "string" && value) ?? values[0];
  return found ? value_text(found[1]).trim().slice(0, PREVIEW_LENGTH) : "";
}

export function describe_card(card) {
  const { run } = state;
  if (card.kind === "inputs") return { status: run && !run.detached ? "cooked" : "idle", label: "", time: "", preview: "" };
  if (card.kind === "outputs") {
    const outputs = level_outputs();
    const done = Object.keys(outputs).length > 0;
    return { status: done ? "cooked" : "idle", label: "", time: "", preview: preview_of(outputs) };
  }
  const path = join_path(state.steps, card.id);
  // The card may have been drawn before the last change of a value.
  const node = find_node(current_body(), card.id) ?? card.node;
  const info = run?.nodes.get(path);
  const preview = info?.error ?? REASONS[info?.reason] ?? preview_of(outputs_of(path, node));
  return {
    status: info?.status ?? "idle",
    label: label_of(info),
    time: time_of(info),
    preview: preview || (info ? "" : plan_of(node)),
    can_cook: !is_busy() && Boolean(design_node(card.id)),
  };
}

/** Return what to show of a node before it cooks: what it is for, or its text. */
function plan_of(node) {
  const text = Object.values(node.inputs ?? {}).find((value) => typeof value === "string");
  return (node.description || text || "").slice(0, PREVIEW_LENGTH);
}

export function cost_text(cost) {
  return cost ? `$${cost.toFixed(cost < 0.01 ? 5 : 2)}` : "";
}
