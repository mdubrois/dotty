/** Lets people resize the panels. This browser keeps the widths. */

import { keep_in_place } from "./canvas.js";
import { by_id } from "./dom.js";

const KEY = "dotty.panels";
const SMALLEST = 220;
/** The largest part of the window for one panel, as in style.css. */
const LARGEST = 0.45;
const STEP = 20;

function kept_widths() {
  try {
    return JSON.parse(localStorage.getItem(KEY)) ?? {};
  } catch (error) {
    console.warn(`The widths of the panels are not known: ${error.message}`);
    return {};
  }
}

function keep_width(panel, width) {
  try {
    const widths = { ...kept_widths(), [panel]: width };
    localStorage.setItem(KEY, JSON.stringify(widths));
  } catch (error) {
    console.warn(`The width of the panel is not kept: ${error.message}`);
  }
}

/** Set the width of a panel, or its first one with null. */
function show_width(panel, width) {
  const { style } = by_id("main");
  keep_in_place(() => {
    if (width === null) style.removeProperty(`--${panel}_width`);
    else style.setProperty(`--${panel}_width`, `${width}px`);
  });
}

/** Make the bar next to a panel resize it. `side` is 1 on its right, -1 on its left. */
function start_bar(panel, side) {
  const bar = by_id(`${panel}_resizer`);
  const width_now = () => by_id(panel).getBoundingClientRect().width;
  const resize = (width) => {
    const largest = Math.max(SMALLEST, window.innerWidth * LARGEST);
    const right = Math.round(Math.min(largest, Math.max(SMALLEST, width)));
    show_width(panel, right);
    return right;
  };
  let drag = null;
  bar.addEventListener("pointerdown", (event) => {
    if (event.button !== 0) return;
    event.preventDefault();
    bar.setPointerCapture(event.pointerId);
    bar.classList.add("active");
    drag = { x: event.clientX, width: width_now(), last: null };
  });
  bar.addEventListener("pointermove", (event) => {
    if (drag) drag.last = resize(drag.width + side * (event.clientX - drag.x));
  });
  bar.addEventListener("lostpointercapture", () => {
    if (drag?.last) keep_width(panel, drag.last);
    drag = null;
    bar.classList.remove("active");
  });
  bar.addEventListener("keydown", (event) => {
    const direction = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
    if (!direction) return;
    event.preventDefault();
    keep_width(panel, resize(width_now() + side * direction * STEP));
  });
  bar.addEventListener("dblclick", () => {
    show_width(panel, null);
    keep_width(panel, null);
  });
}

/** Give the panels the widths that were kept, and let people change them. */
export function start_resizing() {
  const widths = kept_widths();
  for (const [panel, side] of [["side", 1], ["details", -1]]) {
    if (Number.isFinite(widths[panel])) show_width(panel, widths[panel]);
    start_bar(panel, side);
  }
}
