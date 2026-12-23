import { h, api, fill, part, waiting, problem, cap, plural, $ } from "../lib.js";
import { lanes, lanesKey } from "../lanes.js";
import { momentList } from "../moments.js";
import { lens, lensPicker, state } from "../main.js";

export default function day(ctx) {
  const el = h("div.day", h("div.wait", h("i"), h("i"), h("i.tall")));
  let date = ctx.args[0] || "", room = "", head, strips, rows, last;
  const go = (d) => { ctx.go(`day${d ? `/${d}` : ""}`); };
  async function load() {
    try {
      const d = last = await api(`/api/day${date ? `?date=${date}` : ""}${lens.query(date ? "&" : "?")}`), home = await pets();
      if (!head) { const [a, w, c] = [h("div"), h("div.strips"), h("div")]; fill(el, a, w, c); head = part(a); strips = part(w); rows = part(c); requestAnimationFrame(() => { const b = $(".scroller", w); if (b) b.scrollLeft = Math.max(0, (d.upto / d.length) * b.scrollWidth - b.clientWidth * .8); }); }
      const as = state.agents.find((a) => a.id === lens.id);
      head([d.label, d.prev, d.next, as, state.agents, d.moments.length], () => h("div.head", h("div", h("h1", d.today ? "Today" : d.label), d.weekday !== d.label && h("p", d.weekday)),
        h("div.row.gap", h("div.steps", h("button.btn.small", { "aria-label": "The day before", disabled: !d.prev, onclick: () => go(d.prev) }, "‹"), h("input", { type: "date", "aria-label": "Pick a day", value: d.date, min: d.first, onchange: (e) => e.target.value && go(e.target.value) }), h("button.btn.small", { "aria-label": "The day after", disabled: !d.next, onclick: () => go(d.next) }, "›")), lensPicker(as?.id || "", load))));
      strips([d.lanes, d.agent_lanes, Math.round(d.upto / 5), home], () => !d.lanes.length ? null : [h("div.scroller", lanes(d, { as, pets: as ? {} : home, width: Math.max(el.clientWidth, 820) - 140, onpick: (r) => { room = room === r ? "" : r; draw(d, as, home); $(".moments", el)?.scrollIntoView({ block: "nearest", behavior: "smooth" }); } })), h("div.under", lanesKey(as), h("p.small.dim", summary(d, as)))]);
      draw(d, as, home);
    } catch (e) { if (!last) fill(el, problem(e, load)); }
  }
  const draw = (d, as, home) => {
    const rooms = [...new Set(d.moments.map((m) => m.room))], ms = d.moments.filter((m) => !room || m.room === room);
    rows([d.moments, as, room, home], () => d.moments.length ? [h("div.chips", { role: "group", "aria-label": "Show one room" }, ["", ...rooms].map((r) => h("button.chip", { "data-key": `room-${r}`, "aria-pressed": String(r === room), onclick: () => { room = r; draw(d, as, home); } }, r ? cap(r) : "Every room"))),
      momentList(ms, { as, pets: as ? {} : home, q: lens.query("&"), onchange: load })] : h("div.empty", h("h3", "Nothing recorded"), h("p", d.today ? "The first thing a camera notices today shows up here." : "The cameras were off, or this was before they were set up.")));
  };
  load();
  return { el, refresh: (c) => { if (!last || last.today || c.has("agents")) load(); } };
}

let named;
const pets = async () => (named ??= (await api("/api/household")).profile.pets.reduce((o, p) => (p.name && p.count === 1 ? { ...o, [p.kind]: p.name } : o), {}));
const summary = (d, as) => {
  if (!d.moments.length) return "";
  if (!as) { const used = d.lanes.filter((l) => l.people.length).length; return `${plural(d.moments.length, "moment")} in ${plural(used, "room")}.`; }
  const all = d.moments.filter((m) => m.sees !== "none").length;
  return `${as.name} could tell you about ${all} of ${plural(d.moments.length, "moment")}.`;
};
