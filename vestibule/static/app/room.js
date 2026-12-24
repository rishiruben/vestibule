// One room: what's there now, who can look in, and what happened in it today.
import { h, dialog, api, fill, waiting, cap, KIND, KINDS, list } from "./lib.js";
import { momentList } from "./moments.js";
import { lens } from "./main.js";
import { lookNow } from "./look.js";

export function roomSheet(name, d, reload) {
  const r = d.rooms.find((x) => x.room === name), as = d.as;
  if (!r) return dialog(cap(name), [h("p.dim", "There’s no camera in this room. It’s only on the plan."), h("div.row", h("a.btn", { href: "#/settings/cameras", onclick: () => box.close() }, "Add a camera"))]);
  const now = r.online ? [r.people ? `${r.people === 1 ? "1 person" : `${r.people} people`}${r.doing.length ? `, ${r.doing.join(", ")}` : ""}` : "Nobody", ...r.pets.map((p) => `${d.pets[p.pet] || cap(p.pet)}${p.doing ? `, ${p.doing}` : ""}`), ...r.items.map((i) => `${cap(i.item)}${i.where ? `, ${i.where}` : ""}`)] : [];
  const past = h("div", waiting());
  const guests = d.agents.filter((a) => r.seen_by.some((s) => s.id === a.id));
  const kinds = (a) => { const c = r.cameras.map((x) => x.id), k = new Set([...(c.some((id) => a.access[id]) ? c.flatMap((id) => a.access[id] || []) : a.access["*"] || [])]); return KINDS.filter((x) => k.has(x)).map((x) => KIND[x].toLowerCase()); };
  // Any camera in the room that's on. It's a look for you, so not while you're seeing the home as an agent.
  const cams = as || r.not_recorded || !d.watching.on ? [] : r.cameras.filter((c) => c.enabled && (c.online || c.looking));
  const look = h("div", cams.map((c) => h("button.btn", { onclick: () => fill(look, lookNow({ camera: c.id, rooms: [{ camera: c.id, room: name, name: c.name }] })) }, cams.length > 1 ? `Look through ${c.name}` : "Look now")));
  const box = dialog(cap(name), [
    r.not_recorded ? h("p", "A house rule says nothing is recorded here.") : !r.online ? h("p.dim", r.looking ? "Your model is looking at the first picture. That can take a minute." : r.updated ? `The camera was last seen ${r.cameras[0].last_seen}.` : "No picture from this camera yet.")
      : h("ul.plain", as && r.facts ? r.facts.map((f) => h("li", f.sees ? h("span.glass", cap(f.text)) : [h("span.held", { tabindex: 0 }, cap(f.text)), h("small.dim", ` ${f.why}`)])) : now.map((t) => h("li", t.replace(/\btv\b/g, "TV")))),
    cams.length ? look : null,
    h("div", h("h3", "Who can look in"), r.private ? h("p.dim", `No agent. Your house rule “${r.private}” covers this room.`) : guests.length ? h("ul.plain", guests.map((a) => h("li", h("a", { href: `#/agents/${a.id}`, onclick: () => box.close() }, a.name), h("span.dim", a.detail === "aggregate" ? ": only whether someone is home" : `: ${list(kinds(a))}`)))) : h("p.dim", "No agent.")),
    h("div", h("h3", "Today"), past)], { onclose: () => {} });
  api(`/api/day${lens.query()}`).then((day) => { const ms = day.moments.filter((m) => m.room === name); fill(past, ms.length ? momentList(ms.slice(0, 12), { as, pets: as ? {} : d.pets, q: lens.query("&"), rooms: false, onchange: reload }) : h("p.dim", "Nothing yet.")); }, (e) => fill(past, h("p.bad", e.message)));
  return box;
}
