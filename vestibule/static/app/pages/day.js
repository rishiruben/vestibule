import { h, api, fill, part, waiting, problem, cap, plural, $ } from "../lib.js";
import { lanes, lanesKey } from "../lanes.js";
import { momentList } from "../moments.js";
import { lens, lensPicker, state } from "../main.js";
import { replay } from "../replay.js";
import { minuteOf } from "../then.js";

export default function day(ctx) {
  const el = h("div.day", h("div.wait", h("i"), h("i"), h("i.tall")));
  let date = ctx.args[0] || "", room = "", head, strips, rows, last, then;
  const go = (d) => { ctx.go(`day${d ? `/${d}` : ""}`); };
  async function load() {
    try {
      const d = last = await api(`/api/day${date ? `?date=${date}` : ""}${lens.query(date ? "&" : "?")}`), home = await pets();
      const as = state.agents.find((a) => a.id === lens.id);
      if (!head) {
        const [a, p, w, c] = [h("div"), h("div"), h("div.strips"), h("div")];
        fill(el, a, p, w, c); head = part(a); strips = part(w); rows = part(c);
        then = replay(p, w, { onroom: (r) => { room = room === r ? "" : r; draw(last, state.agents.find((x) => x.id === lens.id), named); }, onmove: mark });
        requestAnimationFrame(() => { const b = $(".scroller", w); if (b && !then.open) b.scrollLeft = Math.max(0, (last.upto / last.length) * b.scrollWidth - b.clientWidth * .8); });
      }
      head([d.label, d.prev, d.next, as, state.agents, d.moments.length > 0], () => h("div.head", h("div", h("h1", d.today ? "Today" : d.label), d.weekday !== d.label && h("p", d.weekday)),
        h("div.row.gap", h("div.steps", h("button.btn.small", { "aria-label": "The day before", disabled: !d.prev, onclick: () => go(d.prev) }, "‹"), h("input", { type: "date", "aria-label": "Pick a day", value: d.date, min: d.first, onchange: (e) => e.target.value && go(e.target.value) }), h("button.btn.small", { "aria-label": "The day after", disabled: !d.next, onclick: () => go(d.next) }, "›")),
          d.moments.length ? h("button.btn.small.playday", { onclick: () => { then.close(); then.play(); } }, "Play the day") : null, lensPicker(as?.id || "", load))));
      strips([d.lanes, d.agent_lanes, d.asked, Math.round(d.upto / 5), home], () => !d.moments.length && !d.asked.length ? null : [h("div.scroller", lanes(d, { as, pets: as ? {} : home, width: Math.max(el.clientWidth, 820) - 140, onpoint: (m) => then.go(m), onhover: (m) => { $(".strips", el).classList.toggle("hovered", m !== null); if (!then.open && m !== null) then.line(m); } })), h("div.under", lanesKey(as, d.asked.length > 0), h("p.small.dim", summary(d, as)))]);
      then.load(d, as);
      draw(d, as, home);
    } catch (e) { if (!last) fill(el, problem(e, load)); }
  }
  // The lines of the list that were going on at that minute.
  const mark = (m) => { for (const li of el.querySelectorAll(".moments > li[data-a]")) li.classList.toggle("then-on", m !== null && li.dataset.a <= m + .5 && m <= Math.max(Number(li.dataset.b), Number(li.dataset.a) + 2)); };
  const draw = (d, as, home) => {
    const rooms = [...new Set(d.moments.map((m) => m.room))], ms = d.moments.filter((m) => !room || m.room === room);
    rows([d.moments, as, room, home], () => d.moments.length ? [h("div.chips", { role: "group", "aria-label": "Show one room" }, ["", ...rooms].map((r) => h("button.chip", { "data-key": `room-${r}`, "aria-pressed": String(r === room), onclick: () => { room = r; draw(d, as, home); } }, r ? cap(r) : "Every room"))),
      momentList(ms, { as, pets: as ? {} : home, q: lens.query("&"), onchange: load })] : h("div.empty", h("h3", "Nothing recorded"), h("p", d.today ? "The first thing a camera notices today shows up here." : "The cameras were off, or this was before they were set up.")));
    mark(then.minute);
  };
  load().then(() => { const m = last && minuteOf(last, ctx.args[1]); if (m !== null && m !== undefined && last.moments.length) then.go(m); });
  return { el, leave: () => then?.stop(), refresh: (c) => { if (!last || last.today || c.has("agents")) load(); } };
}

let named;
const pets = async () => (named ??= (await api("/api/household")).profile.pets.reduce((o, p) => (p.name && p.count === 1 ? { ...o, [p.kind]: p.name } : o), {}));
const summary = (d, as) => {
  if (!d.moments.length) return "";
  if (!as) { const used = d.lanes.filter((l) => l.people.length).length; return `${plural(d.moments.length, "moment")} in ${plural(used, "room")}.`; }
  const all = d.moments.filter((m) => m.sees !== "none").length;
  return `${as.name} could tell you about ${all} of ${plural(d.moments.length, "moment")}.`;
};
