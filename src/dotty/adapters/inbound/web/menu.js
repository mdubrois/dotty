/** The menus that open over the graph: with a right click, and to search a list. */

import { by_id, element, icon } from "./dom.js";

const EDGE = 8;
let before = null;

/** Close the menu, and give the focus back to what had it. */
export function close_menu() {
  const menu = by_id("menu");
  if (menu.hidden) return;
  const had_focus = menu.contains(document.activeElement);
  menu.hidden = true;
  if (had_focus) before?.focus({ preventScroll: true });
}

function on_key(event) {
  // The page has its own keys, such as Delete.
  event.stopPropagation();
  const items = [...by_id("menu").querySelectorAll("input, button:enabled")];
  const place = items.indexOf(document.activeElement);
  const step = { ArrowDown: 1, ArrowUp: -1 }[event.key];
  if (event.key === "Escape" || event.key === "Tab") close_menu();
  else if (step && items.length) items.at((place + step) % items.length).focus();
  else return;
  event.preventDefault();
}

/** Show elements in the menu, at a place of the screen. */
function show(role, title, children, x, y) {
  close_menu();
  before = document.activeElement;
  const menu = by_id("menu");
  menu.setAttribute("role", role);
  menu.setAttribute("aria-label", title);
  menu.replaceChildren(...children);
  menu.hidden = false;
  const { width, height } = menu.getBoundingClientRect();
  menu.style.left = `${Math.max(EDGE, Math.min(x, window.innerWidth - width - EDGE))}px`;
  menu.style.top = `${Math.max(EDGE, Math.min(y, window.innerHeight - height - EDGE))}px`;
  menu.querySelector("input, button:enabled")?.focus({ preventScroll: true });
}

/**
 * Open the menu at a place of the screen.
 *
 * An item has a `label`, an `icon`, an `action`, and may have a `hint` and be
 * `disabled` or a `danger`.
 */
export function open_menu(title, items, x, y) {
  const buttons = items.map((item) =>
    element("button", {
      type: "button",
      role: "menuitem",
      className: item.danger ? "danger" : "",
      disabled: Boolean(item.disabled),
      on_click: () => {
        close_menu();
        item.action();
      },
    }, icon(item.icon), element("span", {}, item.label), item.hint ? element("small", {}, item.hint) : null),
  );
  show("menu", title, buttons, x, y);
}

/**
 * Open a search field at a place of the screen, with what it finds under it.
 *
 * `find` returns the items for a text: a `label`, a `hint`, a `title` and a `value`,
 * which `on_choice` receives. Enter in the field chooses the first. `nothing` is
 * shown when there is none.
 */
export function open_search(title, find, on_choice, x, y, nothing) {
  const list = element("div", { className: "found" });
  const choose = (value) => {
    close_menu();
    on_choice(value);
  };
  const update = () => {
    const buttons = find(field.value).map((item) =>
      element("button", { type: "button", title: item.title, on_click: () => choose(item.value) },
        element("span", {}, item.label), element("small", {}, item.hint)),
    );
    list.replaceChildren(...(buttons.length ? buttons : [element("p", { className: "hint" }, nothing)]));
    list.scrollTop = 0;
  };
  const field = element("input", {
    type: "search", placeholder: title, "aria-label": title, spellcheck: false, autocomplete: "off", on_input: update,
    on_keydown: (event) => {
      if (event.key !== "Enter" || event.isComposing) return;
      event.preventDefault();
      list.querySelector("button")?.click();
    },
  });
  update();
  show("dialog", title, [field, list], x, y);
}

/** Make the menu close when people do something else. */
export function start_menu() {
  const menu = by_id("menu");
  menu.addEventListener("keydown", on_key);
  menu.addEventListener("contextmenu", (event) => event.preventDefault());
  const outside = (event) => menu.contains(event.target) || close_menu();
  document.addEventListener("pointerdown", outside, true);
  document.addEventListener("wheel", outside, { capture: true, passive: true });
  document.addEventListener("keydown", (event) => event.key === "Escape" && close_menu());
  window.addEventListener("blur", close_menu);
  window.addEventListener("resize", close_menu);
}
