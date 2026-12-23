// When something happened, drawn: a row per day, midnight to midnight. A row opens that day.
import { h } from "./lib.js";

const pct = (m) => `${(m / 1440) * 100}%`;
const axis = () => h("div.drow.axis", { "aria-hidden": "true" }, h("b"), h("div.dtrack", [["6 am", 360], ["noon", 720], ["6 pm", 1080]].map(([t, m]) => h("span", { style: { left: pct(m) } }, t))));

export function strip(rows, { glass } = {}) {
  if (!rows?.some((r) => r.bars.length || r.points.length)) return null;
  return h("div.drawn", { class: glass ? "seen" : "" },
    rows.map((r) => h("a.drow", { href: `#/day/${r.date}`, "aria-label": `Open ${r.day}` }, h("b", r.day), h("div.dtrack",
      r.bars.map(([a, b]) => h("i", { style: { left: pct(a), width: `max(2px, ${pct(b - a)})` } })), r.points.map((p) => h("u", { style: { left: pct(p) } })), r.upto < 1440 ? h("em", { style: { left: pct(r.upto) } }) : null))),
    axis());
}

// Two things on each day, one above the other: when nobody was in view, and when an agent could have told.
export function twin(rows) {
  const bars = (xs, what) => xs.map(([a, b]) => h(`i.${what}`, { style: { left: pct(a), width: `max(2px, ${pct(b - a)})` } }));
  return h("figure.twin", h("div.drawn", rows.map((r) => h("div.drow", h("b", r.day), h("div.dtrack", bars(r.bars, "really"), bars(r.told, "guessed"), r.upto < 1440 ? h("em", { style: { left: pct(r.upto) } }) : null))), axis()),
    h("figcaption", h("span", h("i.really"), "Nobody was in view"), h("span", h("i.guessed"), "It could have told")));
}
