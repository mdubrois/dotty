/** Saves the graph on the screen as a PNG image, drawn by the browser itself. */

import { drawn_bounds } from "./canvas.js";
import { by_id } from "./dom.js";
import { download } from "./files.js";

const MARGIN = 40;
/** Pixels of the image for one of the graph, so that text stays sharp. */
const SCALE = 2;
/** Browsers do not make an image with a side much longer than this. */
const LONGEST = 16000;

/** Return the rules of the page, which the image does not inherit. */
function style_rules() {
  const rules = [...document.styleSheets].flatMap((sheet) => [...sheet.cssRules]);
  return rules.map((rule) => rule.cssText).join("\n");
}

/** Return the graph as an SVG image of a size, holding the same elements as the page. */
function as_svg({ left, top, width, height }) {
  const world = by_id("world").cloneNode(true);
  world.style.transform = `translate(${-left}px, ${-top}px)`;
  // Neither the buttons of the cards nor what is selected are part of the picture.
  for (const node of world.querySelectorAll(".cook, .grip")) node.remove();
  for (const node of world.querySelectorAll(".selected, .chosen")) node.classList.remove("selected", "chosen");
  const style = document.createElement("style");
  style.textContent = style_rules();
  const page = document.createElement("div");
  const look = getComputedStyle(document.body);
  Object.assign(page.style, {
    position: "relative", width: `${width}px`, height: `${height}px`, overflow: "hidden",
    font: look.font, color: look.color, background: look.backgroundColor,
  });
  page.append(style, world);
  const markup = new XMLSerializer().serializeToString(page);
  return `<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}">` +
    `<foreignObject width="100%" height="100%">${markup}</foreignObject></svg>`;
}

/** Return `name-YYYY-MM-DD-HH-MM-SS.png`, with the local time. */
export function picture_name(name, now = new Date()) {
  const two = (number) => String(number).padStart(2, "0");
  const day = [now.getFullYear(), two(now.getMonth() + 1), two(now.getDate())];
  const time = [two(now.getHours()), two(now.getMinutes()), two(now.getSeconds())];
  return `${(name || "graph").replace(/[^\w.-]+/g, "_")}-${[...day, ...time].join("-")}.png`;
}

/** Download the level on the screen, all of it, as an image named after the graph. */
export async function save_picture(name) {
  const bounds = drawn_bounds();
  if (!bounds) return;
  const size = {
    left: bounds.left - MARGIN, top: bounds.top - MARGIN,
    width: Math.ceil(bounds.right - bounds.left + 2 * MARGIN),
    height: Math.ceil(bounds.bottom - bounds.top + 2 * MARGIN),
  };
  const image = new Image();
  // A data address: a blob one would forbid reading the pixels back.
  image.src = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(as_svg(size))}`;
  await image.decode();
  const scale = Math.min(SCALE, LONGEST / size.width, LONGEST / size.height);
  const canvas = document.createElement("canvas");
  canvas.width = Math.round(size.width * scale);
  canvas.height = Math.round(size.height * scale);
  canvas.getContext("2d").drawImage(image, 0, 0, canvas.width, canvas.height);
  const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/png"));
  if (!blob) throw new Error("This graph is too large for the browser to make an image of it.");
  download(picture_name(name), blob);
}
