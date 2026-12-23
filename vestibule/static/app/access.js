// What an agent may see: a row per room, a column per kind of thing. Used when you let one in and when
// you change your mind.
import { h, KIND, KINDS, cap, list, choose, field, plural } from "./lib.js";
import { layout, structure, roomBox } from "./plan.js";

export const same = (a, b) => a.length === b.length && a.every((x) => b.includes(x));
// {camera: [kinds]} for every camera, from the short form where "*" stands for the rest.
export const spread = (access, cams) => Object.fromEntries(cams.map((c) => [c.id, [...(access[c.id] ?? access["*"] ?? [])]]));
export function squeeze(rows, later, cams) {
  const out = later.length ? { "*": later } : {};
  for (const c of cams) if (!same(rows[c.id], later)) out[c.id] = rows[c.id];
  return Object.keys(out).length ? out : { "*": [] };
}

export function table(v, cams, onchange) {
  const cols = [...KINDS.map((k) => [k, KIND[k]]), ["pictures", "Blurred pictures"]];
  const has = (c, k) => (k === "pictures" ? v.pictures.includes(c.id) : (c.later ? v.later : v.rows[c.id]).includes(k));
  const set = (c, k, on) => {
    const xs = k === "pictures" ? v.pictures : c.later ? v.later : v.rows[c.id], id = k === "pictures" ? c.id : k, i = xs.indexOf(id);
    if (on && i < 0) xs.push(id); if (!on && i >= 0) xs.splice(i, 1);
  };
  const rows = [...cams, { id: "*", name: "Rooms you add later", room: "Rooms you add later", later: true }];
  const el = h("div.access", { role: "table", "aria-label": "What it may see" });
  const draw = () => {
    el.replaceChildren(h("div.arow.ahead", { role: "row" }, h("span", { role: "columnheader" }), cols.map(([k, n]) => h("span", { role: "columnheader" }, h("i", n)))), ...rows.map((c) => {
      const all = KINDS.every((k) => has(c, k)), two = cams.filter((x) => x.room === c.room).length > 1;
      return h("div.arow", { role: "row", class: c.private ? "priv" : c.later ? "later" : "" }, h("button.aroom", { type: "button", role: "rowheader", title: all ? "Untick the whole row" : "Tick the whole row", onclick: () => { for (const k of KINDS) set(c, k, !all); if (all && !c.later) set(c, "pictures", false); draw(); onchange(); } }, cap(two ? c.name : c.room), c.private ? h("small", "Private") : null),
        cols.map(([k, n]) => {
          const off = k === "pictures" && (c.later || v.detail !== "full");
          return h("button.cell", { type: "button", role: "cell", "data-key": `${c.id}-${k}`, disabled: off, "aria-pressed": String(has(c, k) && !off), "aria-label": `${n}, ${c.later ? "later rooms" : c.room}`, title: off ? "Pictures need the most detailed access" : null, onclick: (e) => { const on = !has(c, k); set(c, k, on); e.currentTarget.setAttribute("aria-pressed", String(on)); onchange(); } }, h("span", n));
        }));
    }));
  };
  draw();
  el.redraw = draw;
  return el;
}

export const DETAIL = [["aggregate", "Only whether someone is home", "A yes or no. No rooms, no times."], ["summary", "Plain facts", "Rooms, times and what happened, as short facts."], ["full", "Facts and answers", "Also answers put into words by your model, and blurred pictures where you tick them."]];
export function limits(v, onchange) {
  const HIST = [["0", "Only right now"], ["24", "The last 24 hours"], ["48", "The last 2 days"], ["168", "The last 7 days"], ["all", "Everything"]];
  const now = v.history_hours == null ? "all" : String(v.history_hours);
  if (!HIST.some(([k]) => k === now)) HIST.splice(1, 0, [now, `The last ${plural(Number(now), "hour")}`]);
  return h("div.limits",
    h("fieldset", h("legend", "How much detail"), DETAIL.map(([k, n, t]) => h("label.pick.tall", h("input", { type: "radio", name: "detail", value: k, checked: v.detail === k, onchange: () => { v.detail = k; if (k !== "full") v.pictures.length = 0; onchange(true); } }), h("span", n, h("small", t))))),
    h("div.two", field("How far back", choose(HIST, now, { onchange: (e) => { v.history_hours = e.target.value === "all" ? null : Number(e.target.value); onchange(); } })),
      field("Until", choose([...(v.ends ? [["keep", v.ends]] : []), ["always", "You end it"], ["day", "This time tomorrow"], ["week", "A week from now"], ["720", "A month from now"]], v.expires ?? (v.ends ? "keep" : "always"), { onchange: (e) => { v.expires = e.target.value; onchange(); } }))));
}

// The house as this access would show it.
export function smallPlan(plan, cams, v, width) {
  const L = layout(plan, width, { margin: -14, flat: true }), lit = new Set(cams.filter((c) => !c.private && v.rows[c.id].length && v.detail !== "aggregate").map((c) => c.room));
  const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  s.setAttribute("width", L.width); s.setAttribute("height", L.height);
  for (const [n, b] of Object.entries(plan.rooms)) { const r = document.createElementNS("http://www.w3.org/2000/svg", "rect"); for (const [k, x] of Object.entries({ x: L.X(b.x), y: L.Y(b.y), width: b.w * L.ux, height: b.h * L.uy, class: `floor ${lit.has(n) ? "lit" : "shut"}` })) r.setAttribute(k, x); s.append(r); }
  s.append(structure(L, { glazed: lit }));
  return h("div.plan.phone.mini", { style: { height: `${L.height}px` }, "aria-label": `It can look into ${lit.size ? list([...lit]) : "no room"}` }, s, Object.entries(plan.rooms).map(([n, b]) => h("div.room.small", { class: lit.has(n) ? "lit" : "shut", style: roomBox(L, b) }, h("span.name", n))));
}
