// Small helpers every page uses. Elements are built with h(), never from HTML strings: much of what's
// shown was written by agents, documents or a model, and must stay text.

const put = (el, kids) => { for (const k of kids.flat(9)) if (k != null && k !== false && k !== true) el.append(k); return el; };
const attrs = (el, p) => {
  for (const [k, v] of Object.entries(p || {})) {
    if (v == null || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class") el.classList.add(...String(v).split(" ").filter(Boolean));
    else if (k === "style" && typeof v === "object") for (const [a, b] of Object.entries(v)) el.style.setProperty(a, b);
    else if (k === "value" || k === "checked" || k === "selected") el[k] = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  return el;
};
const make = (create) => (spec, props, ...kids) => {
  const [tag, ...cls] = spec.split(".");
  if (props instanceof Node || Array.isArray(props) || typeof props !== "object") { kids.unshift(props); props = null; }
  const el = create(tag || "div");
  if (cls.length) el.classList.add(...cls);
  return put(attrs(el, props), kids);
};
export const h = make((t) => document.createElement(t));
export const svg = make((t) => document.createElementNS("http://www.w3.org/2000/svg", t));
export const fill = (el, ...kids) => { el.replaceChildren(); return put(el, kids); };
export const $ = (sel, root = document) => root.querySelector(sel);

export class ApiError extends Error { constructor(msg, status) { super(msg); this.status = status; } }
export async function api(path, method = "GET", body) {
  let r;
  try {
    r = await fetch(path, { method, headers: body === undefined ? {} : { "Content-Type": "application/json" }, body: body === undefined ? undefined : JSON.stringify(body) });
  } catch { throw new ApiError("Vestibule isn’t answering. Is it still running on your computer?", 0); }
  const data = (r.headers.get("content-type") || "").includes("json") ? await r.json().catch(() => ({})) : {};
  if (r.status === 403 && /sign in/.test(data.error || "")) { location.reload(); await new Promise(() => {}); }
  if (!r.ok) throw new ApiError(cap(data.error || `That didn’t work (error ${r.status})`) + (/[.!?]$/.test(data.error || "") ? "" : "."), r.status);
  return data;
}
export const post = (p, b = {}) => api(p, "POST", b);
export const putJson = (p, b) => api(p, "PUT", b);
export const del = (p) => api(p, "DELETE");

export const cap = (s) => (s ? s[0].toUpperCase() + s.slice(1) : "");
export const plural = (n, one, many) => `${n.toLocaleString("en")} ${n === 1 ? one : many || one + "s"}`;
export const list = (xs, and = "and") => (xs.length < 2 ? xs.join("") : `${xs.slice(0, -1).join(", ")} ${and} ${xs.at(-1)}`);
const isOn = (room) => /^(front porch|porch|balcony|patio|deck|terrace|stairs|landing|driveway)$/i.test(room);
export const inThe = (room) => `${isOn(room) ? "on" : "in"} the ${room}`;
// "in the kitchen and living room and on the porch"
export const inThese = (rooms, and = "and") => [["in", rooms.filter((r) => !isOn(r))], ["on", rooms.filter(isOn)]].filter(([, xs]) => xs.length).map(([w, xs]) => `${w} the ${list(xs, and)}`).join(` ${and} `);
export const times = (n) => (n === 1 ? "once" : n === 2 ? "twice" : `${n} times`);
export const KIND = { presence: "Who’s there", activities: "What people do", pets: "Pets", objects: "Things", food: "Meals", workouts: "Workouts", audio: "Sounds", sensors: "Sensors", plants: "Plants" };
export const KINDS = Object.keys(KIND);

// ---------------------------------------------------------------- messages
let toasts;
export function toast(text, { bad = false, action, onaction, stay = bad ? 7000 : 3600 } = {}) {
  toasts ??= document.body.appendChild(h("div.toasts", { role: "status", "aria-live": "polite" }));
  const t = h("div.toast", { class: bad ? "bad" : "" }, h("span", text), action && h("button.link", { onclick: () => { t.remove(); onaction(); } }, action));
  toasts.append(t);
  while (toasts.children.length > 3) toasts.firstChild.remove();
  setTimeout(() => t.remove(), stay);
  return t;
}
// Run something from a button: it shows it's busy, and says what went wrong.
export async function run(btn, fn, done) {
  if (btn?.getAttribute("aria-busy") === "true") return undefined;
  btn?.setAttribute("aria-busy", "true");
  try { const r = await fn(); if (done) toast(done); return r; } catch (e) { toast(e.message, { bad: true }); return undefined; } finally { btn?.removeAttribute("aria-busy"); }
}

// ---------------------------------------------------------------- dialogs
export const icon = {
  x: () => svg("svg", { width: 16, height: 16, viewBox: "0 0 16 16", "aria-hidden": "true" }, svg("path", { d: "M3 3l10 10M13 3L3 13", stroke: "currentColor", "stroke-width": 1.8, "stroke-linecap": "square" })),
  check: () => svg("svg", { width: 15, height: 15, viewBox: "0 0 16 16", "aria-hidden": "true" }, svg("path", { d: "M2.5 8.5l3.6 3.6L13.5 4", fill: "none", stroke: "currentColor", "stroke-width": 2 })),
  bell: () => svg("svg", { width: 13, height: 15, viewBox: "0 0 13 15", "aria-hidden": "true" }, svg("path", { d: "M1 11.5h11M2.5 11.5V6a4 4 0 018 0v5.5M5 14h3", fill: "none", stroke: "currentColor", "stroke-width": 1.5 })),
  picture: () => svg("svg", { width: 17, height: 14, viewBox: "0 0 17 14", "aria-hidden": "true" }, svg("path", { d: "M1 1h15v12H1zM1 10l4.2-4 3.6 3.4 2.4-2.2L16 11", fill: "none", stroke: "currentColor", "stroke-width": 1.4 })),
  more: (open) => svg("svg", { width: 12, height: 12, viewBox: "0 0 12 12", "aria-hidden": "true", class: "chev" }, svg("path", { d: open ? "M2 8l4-4 4 4" : "M2 4l4 4 4-4", fill: "none", stroke: "currentColor", "stroke-width": 1.6 })),
};
export function dialog(title, body, { foot, wide, onclose } = {}) {
  const name = h("h2", { tabindex: -1 }, title), d = h("dialog", { class: wide ? "wide" : "", "aria-label": title }, h("header", name, h("button.x", { "aria-label": "Close", onclick: () => d.close() }, icon.x())), h("div.in", body), foot && h("footer", foot));
  d.addEventListener("close", () => { d.remove(); onclose?.(); });
  d.addEventListener("click", (e) => { if (e.target === d) d.close(); });
  document.body.append(d);
  d.showModal();
  // Start where you'd type. On a phone that would throw up the keyboard, so there it's the title.
  (d.querySelector("[autofocus]") || (matchMedia("(pointer: fine)").matches && d.querySelector(".in :is(input:not([type=radio], [type=checkbox]), select)")) || name).focus();
  return d;
}
export const ask = (title, text, yes, { danger = true } = {}) => new Promise((ok) => {
  let answer = false;
  const d = dialog(title, h("p.dim", text), { onclose: () => ok(answer), foot: [h("button.btn", { onclick: () => d.close() }, "Cancel"), h("button.btn", { class: danger ? "danger" : "main", autofocus: true, onclick: () => { answer = true; d.close(); } }, yes)] });
});

// ---------------------------------------------------------------- fields
let ids = 0;
export function field(label, input, hint) {
  const el = input.matches?.("input,select,textarea") ? input : input.querySelector?.("input,select,textarea");
  if (el && !el.id) el.id = `f${++ids}`;
  const n = hint && h("div.hint", { id: `f${++ids}` }, hint);
  if (n && el) el.setAttribute("aria-describedby", n.id);
  return h("div.field", h("label", { for: el?.id }, label), n, input);
}
export const pick = (label, props) => h("label.pick", h("input", { type: "checkbox", ...props }), h("span", label));
export const choose = (options, value, props) => h("select", props, options.map(([v, t]) => h("option", { value: v, selected: String(v) === String(value) }, t)));
export const toggle = (label, on, onchange) => {
  const b = h("button.switch", { role: "switch", type: "button", "aria-checked": String(!!on), "aria-label": label, onclick: async () => {
    const want = b.getAttribute("aria-checked") !== "true";
    b.setAttribute("aria-checked", String(want));
    try { await onchange(want, b); } catch (e) { b.setAttribute("aria-checked", String(!want)); toast(e.message, { bad: true }); }
  } });
  return b;
};
export const waiting = (...rows) => h("div.wait", { "aria-label": "Loading" }, (rows.length ? rows : [0, 0, 0, 0, 0]).map((r) => h("i", { class: r || "" })));
export const empty = (title, text, ...actions) => h("div.empty", h("h3", title), text && h("p", text), actions.length ? h("div.row", actions) : null);
export const problem = (e, again) => h("div.empty.failed", h("h3", "This page couldn’t load"), h("p", e.message), h("div.row", h("button.btn", { onclick: again }, "Try again")));

// Redraw a part of the page only when what it shows has changed, and never under someone's typing.
export function part(el) {
  let last;
  return (data, draw) => {
    const now = JSON.stringify(data);
    if (now === last || (last !== undefined && el.contains(document.activeElement) && document.activeElement.matches("input,textarea,select"))) return false;
    const keep = el.contains(document.activeElement) ? document.activeElement.dataset?.key : null;
    last = now;
    fill(el, draw(data));
    if (keep) $(`[data-key="${CSS.escape(keep)}"]`, el)?.focus({ preventScroll: true });
    return true;
  };
}
