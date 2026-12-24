// The frame around every page: navigation, the two switches, live updates.
import { h, fill, api, post, dialog, toast, run, toggle, plural, icon, $, problem } from "./lib.js";
import { brand } from "./brand.js";
import { hear, looked } from "./looked.js";

const FIRST = [["", "Home"], ["day", "Day"], ["agents", "Agents"], ["rules", "House rules"]];
const SECOND = [["things", "Things"], ["alerts", "Alerts"], ["plants", "Plants"], ["workouts", "Workouts"]];
const FILES = { "": "home", day: "day", agents: "agents", rules: "rules", things: "things", alerts: "alerts", plants: "plants", workouts: "workouts", settings: "settings", more: "more" };
export const state = { agents: [], watching: { on: true }, door: { open: true }, requests: 0, questions: 0, thirsty: 0, cameras: 0 };

// ---------------------------------------------------------------- the two switches
export async function howLong(title, text, verb) {
  return new Promise((ok) => {
    let answer = null;
    const opt = (label, v) => h("button.btn", { onclick: () => { answer = v; d.close(); } }, label);
    const d = dialog(title, [h("p.dim", text), h("div.row", opt("For an hour", "hour"), opt("Until midnight", "today"), opt(verb, "always"))], { onclose: () => ok(answer) });
  });
}
export async function setWatching(on) {
  if (!on) {
    const how = await howLong("Stop watching", "Every camera stops being looked at. What’s already recorded stays.", "Until I turn it on");
    if (!how) throw new Error("");
    await post("/api/watching", { on: false, for: how });
  } else await post("/api/watching", { on: true });
  await refreshState();
}
export async function setDoor(open) {
  if (!open) {
    const how = await howLong("Close the door", "No agent gets anything until it opens again. They’re told the door is closed, not why.", "Until I open it");
    if (!how) throw new Error("");
    await post("/api/door", { open: false, for: how });
  } else await post("/api/door", { open: true });
  await refreshState();
}
const quietly = (fn) => async (want) => { try { await fn(want); } catch (e) { if (e.message) toast(e.message, { bad: true }); } finally { drawFrame(); } };

function switches() {
  const w = state.watching, d = state.door, n = state.agents.filter((a) => !a.paused).length;
  return h("div.switches",
    h("div", h("b", "Cameras"), toggle("Cameras are watching", w.on, quietly(setWatching)), h("small", !state.cameras ? "None yet" : w.on ? "Watching" : w.until ? `Off until ${w.until.replace("today at ", "")}` : "Off")),
    h("div", h("b", "Door"), toggle("The door is open to your agents", d.open, quietly(setDoor)), h("small", !d.open ? (d.until ? `Closed until ${d.until.replace("today at ", "")}` : "Closed to every agent") : n ? `Open to ${plural(n, "agent")}` : "Open, but no agents yet")));
}

// ---------------------------------------------------------------- navigation
let side, topbar, tabs, main;
const at = () => { const [path] = location.hash.replace(/^#\/?/, "").split("?"); return path.split("/").map(decodeURIComponent); };
const count = (key) => ({ agents: state.requests, "": state.questions, plants: state.thirsty })[key] || 0;
const link = ([key, name], cls) => { const n = count(key); return h("a", { href: `#/${key}`, class: cls || "", "aria-current": at()[0] === key ? "page" : null }, name, n ? h("span.count", { class: key === "agents" ? "" : "plain", "aria-label": `${n} waiting` }, n) : null); };

function drawFrame() {
  if (!side) return;
  const here = at()[0], had = document.activeElement;
  const focusBack = side.contains(had) && had.getAttribute("aria-label");
  fill(side, brand("#/"), h("nav", { "aria-label": "Pages" }, h("ul", FIRST.map((x) => h("li", link(x)))), h("ul", SECOND.map((x) => h("li", link(x)))), h("ul", h("li", link(["settings", "Settings"])))), switches());
  if (focusBack) $(`[aria-label="${CSS.escape(focusBack)}"]`, side)?.focus();
  const w = state.watching, d = state.door;
  fill(topbar, brand("#/"), h("div.row",
    !w.on && h("button.btn.small", { onclick: (e) => run(e.currentTarget, () => setWatching(true)) }, "Cameras off"),
    h("span.doorsw", d.open ? "Door" : "Door closed", toggle("The door is open to your agents", d.open, quietly(setDoor)))));
  const more = SECOND.concat([["settings", "Settings"], ["more", "More"]]).some(([k]) => k === here);
  fill(tabs, FIRST.map(([k, n]) => link([k, n === "House rules" ? "Rules" : n])), h("a", { href: "#/more", "aria-current": more ? "page" : null }, "More", state.thirsty ? h("span.count.plain", state.thirsty) : null));
  document.title = `${state.requests ? `(${state.requests}) ` : ""}Vestibule`;
}
export { switches };
export async function refreshState() {
  try { Object.assign(state, await api("/api/state")); hear(state.ts); drawFrame(); } catch { /* the banner says so */ }
}

// ---------------------------------------------------------------- whose eyes
export const lens = {
  get id() { return sessionStorage.getItem("as") || ""; },
  set id(v) { v ? sessionStorage.setItem("as", v) : sessionStorage.removeItem("as"); },
  query(first = "?") { const id = this.id; return id && state.agents.some((a) => a.id === id) ? `${first}as=${encodeURIComponent(id)}` : ""; },
};
export function lensPicker(current, onchange) {
  if (!state.agents.length) return null;
  const all = [{ id: "", name: "You" }, ...state.agents], set = (id) => { lens.id = id; onchange(id); };
  if (state.agents.length > 4) return h("label.lens.many", h("span", "Seen by"), h("select", { onchange: (e) => set(e.target.value) }, all.map((a) => h("option", { value: a.id, selected: a.id === current }, a.name))));
  const keys = (e) => {
    const step = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[e.key];
    if (step) { e.preventDefault(); const i = all.findIndex((a) => a.id === current); set(all[(i + step + all.length) % all.length].id); }
  };
  return h("div.lens", { role: "radiogroup", "aria-label": "Show the home as seen by", onkeydown: keys }, h("span", { "aria-hidden": "true" }, "Seen by"),
    all.map((a) => h("button", { role: "radio", "data-key": `lens-${a.id}`, "aria-checked": String(a.id === current), tabindex: a.id === current ? 0 : -1, class: a.id ? "them" : "", onclick: () => set(a.id) }, a.name)));
}

// ---------------------------------------------------------------- pages
let page = null, turn = 0, broken = false;
async function show() {
  const [name, ...args] = at(), mine = ++turn;
  page?.leave?.();
  page = null; broken = false;
  drawFrame();
  if (!(name in FILES)) { location.hash = "#/"; return; }
  try {
    const mod = await import(`./pages/${FILES[name]}.js`);
    if (mine !== turn) return;
    page = mod.default({ args, state, go: (to) => { location.hash = `#/${to}`; }, again: show });
    fill(main, page.el);
    main.dataset.page = FILES[name];
    scrollTo(0, 0);
    if (moved) main.focus({ preventScroll: true });
  } catch (e) {
    if (mine !== turn) return;
    broken = true;
    fill(main, problem(/import/.test(e.message) ? new Error("Vestibule isn’t answering. Is it still running on your computer?") : e, show));
  }
}
let moved = false;
addEventListener("hashchange", () => { moved = true; show(); });

// ---------------------------------------------------------------- live
let lost, soon, pending = new Set();
function listen() {
  const es = new EventSource("/api/live");
  es.onopen = () => { clearTimeout(lost); lost = null; $(".offline")?.remove(); if (broken || $("main .failed")) show(); };
  es.onmessage = (m) => {
    const { changed, first } = JSON.parse(m.data);
    if (first && !listen.again) { listen.again = true; return; }
    changed.forEach((c) => pending.add(c));
    clearTimeout(soon);
    soon = setTimeout(() => { const c = pending; pending = new Set(); if (["switches", "agents", "requests", "questions", "events"].some((k) => c.has(k))) refreshState(); page?.refresh?.(c); }, 120);
  };
  es.onerror = () => {
    lost ??= setTimeout(() => { if (!$(".offline")) document.body.append(h("div.toast.bad.offline", { role: "alert" }, "Vestibule isn’t answering. Trying again…")); }, 4000);
    if (es.readyState === 2) { es.close(); setTimeout(listen, 3000); }
  };
}

looked.onreturn = () => page?.refresh?.(new Set(["events"]));
addEventListener("visibilitychange", () => { if (!document.hidden) refreshState(); });

side = h("aside.side"); topbar = h("header.topbar"); tabs = h("nav.tabs", { "aria-label": "Pages" }); main = h("main", { id: "main", tabindex: -1 });
$("#app").append(side, topbar, main, tabs);
drawFrame();
(async () => { await refreshState(); await show(); listen(); })();      // not a top-level await: the pages import this file
