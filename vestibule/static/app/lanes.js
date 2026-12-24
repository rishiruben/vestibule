// A day as a strip per room, midnight to midnight: solid bars for people, thin ones for pets, ticks for
// single things. Seen through an agent's eyes, what it was told turns to glass and the rest stays grey.
import { h, cap, plural, list } from "./lib.js";

const nice = (t) => t.replace(/\btv\b/g, "TV");
// `onpoint(minute)`: someone pointed at a time. `onhover(minute or null)`: the mouse is over one.
export function lanes(day, { onpoint, onhover, pets = {}, as, width = 1000 } = {}) {
  const pct = (m) => `${(m / day.length) * 100}%`, wide = (a, b) => ({ left: pct(a), width: `max(3px, ${((b - a) / day.length) * 100}%)` });
  const told = new Map((day.agent_lanes || []).map((l) => [l.room, l])), exactly = (m) => (e) => { e.stopPropagation(); onpoint(m); };
  const strip = (lane, theirs) => {
    const cls = as ? (theirs ? " told" : " all") : "", when = (s) => (s.live ? `since ${s.from}` : s.began_before ? `until ${s.to}` : `${s.from} to ${s.to}`);
    const doing = (s) => nice(list(s.doing.slice(0, 3)));
    return [lane.people.map((s) => h("button.bar", { class: `p${Math.min(3, s.count)}${cls}${s.live ? " live" : ""}`, style: wide(s.a, s.b), title: `${plural(s.count, "person", "people")}${s.doing.length ? `, ${doing(s)}` : ""}, ${when(s)}`, "aria-label": `${lane.room}: ${plural(s.count, "person", "people")}, ${when(s)}`, onclick: (e) => { if (!e.detail) exactly(s.a)(e); } },
      s.doing.length && !(as && !theirs) && ((s.b - s.a) / day.length) * width > s.doing[0].length * 7 + 16 ? h("span", nice(s.doing[0])) : null)),
    lane.pets.map((s) => h("span.pet", { class: cls, style: wide(s.a, s.b), title: `${pets[s.subject] || cap(s.subject)}${s.doing.length ? `, ${doing(s)}` : ""}, ${when(s)}` })),
    lane.points.map((p) => h("button.pt", { class: cls, style: { left: pct(p.a) }, title: `${cap(nice(p.text))}, ${p.time}`, "aria-label": `${lane.room}: ${p.text}, ${p.time}`, onclick: exactly(p.a) }))];
  };
  const now = () => (day.today ? h("em") : null);
  const el = h("div.lanes", { style: { "--upto": pct(day.upto) } },
    h("div.lane.hours", { "aria-hidden": "true" }, h("b"), h("div.track", day.hours.slice(0, -1).map((x) => h("i", { style: { left: pct(x.a) } }, x.label)))),
    day.lanes.map((l) => h("div.lane", { "data-room": l.room }, h("b", l.room), h("div.track", strip(l, false), as && told.has(l.room) ? strip(told.get(l.room), true) : null, now()))),
    day.asked.length ? h("div.lane.asked", h("b", "At the door"), h("div.track", day.asked.map((x) => h("button.knock", { class: x.ok ? "" : "no", style: { left: pct(x.a) }, title: `${x.name}: ${x.asked} ${x.time}`, "aria-label": `${x.name} asked at ${x.time}: ${x.asked}`, onclick: exactly(x.a) })), now())) : null,
    h("div.cursor", { "aria-hidden": "true" }, h("span")));
  const minute = (e) => { const r = el.querySelector(".hours .track").getBoundingClientRect(); return e.clientX < r.left ? null : Math.min(day.upto, ((e.clientX - r.left) / r.width) * day.length); };
  el.addEventListener("click", (e) => { const m = minute(e); if (m !== null) onpoint(m); });
  el.addEventListener("pointermove", (e) => { if (e.pointerType === "mouse") onhover(minute(e)); });
  el.addEventListener("pointerleave", () => onhover(null));
  return el;
}

export const lanesKey = (as, asked) => h("p.key", as ? [h("i.k-told"), `${as.name} knows`, h("i.k-all"), "Not told"] : [h("i.k-people"), "People", h("i.k-pet"), "Pets", h("i.k-pt"), "Something else happened"], asked && [h("i.k-knock"), as ? "It asked something" : "An agent asked something"]);
