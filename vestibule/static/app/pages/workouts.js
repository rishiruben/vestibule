import { h, api, del, fill, part, run, ask, dialog, waiting, problem, empty, cap, plural, list } from "../lib.js";
import { reps } from "../reps.js";
import { needed } from "../downloads.js";

const BONES = [[11, 12], [11, 13], [13, 15], [12, 14], [14, 16], [11, 23], [12, 24], [23, 24], [23, 25], [25, 27], [24, 26], [26, 28]];

export default function workouts() {
  const el = h("div.narrower", waiting());
  let rows;
  const start = () => h("a.btn.main", { href: "/workout" }, "Start a set");
  async function load() {
    try {
      const [{ sets, days }, { pose }] = await Promise.all([api("/api/workouts?limit=60"), api("/api/downloads")]);
      if (!rows) {
        const a = h("div");
        fill(el, h("div.head", h("div", h("h1", "Workouts"), h("p", "This device’s camera counts your reps and watches your form. The video never leaves it: Vestibule keeps the numbers and a few still pictures.")), pose.ready && sets.length ? start() : null), a);
        rows = part(a);
      }
      rows([sets, pose.ready], () => [pose.ready ? null : needed("pose", "One download first", "To follow a body, the page needs a small model from Google. It’s fetched once, checked, and kept on this computer.", () => { rows = null; load(); }),
        sets.length ? byDay(sets, days) : pose.ready ? empty("No sets yet", "Stand where the camera sees all of you, pick an exercise or let it work out which one, and go. On a signed-in phone, this same page works too.", start(), h("a.btn", { href: "#/settings/devices" }, "Use a phone")) : null]);
    } catch (e) { if (!rows) fill(el, problem(e, load)); }
  }
  const byDay = (sets, days) => { const g = new Map(); for (const s of sets) { const k = days[s.id][0]; g.set(k, [...(g.get(k) || []), s]); } return [...g].map(([d, xs]) => h("section.wday", h("h2", d), h("ul", xs.map((s) => set(s, days[s.id][1]))))); };
  const set = (s, time) => { const m = s.summary, what = m.label === "Exercise" ? plural(s.reps, "rep") : `${s.reps} ${m.label.toLowerCase()}${s.reps === 1 ? "" : "s"}`; return h("li", h("div.wset", h("div", h("h3", cap(what)), h("p.small.dim", `${time}, ${Math.round(m.seconds)} seconds${s.form != null ? `, form ${s.form} of 100` : ""}`)), reps(m)),
    m.issues.length ? h("ul.plain.small", m.issues.map((i) => h("li", `${i.say} (${i.reps.length > 1 ? "reps" : "rep"} ${list(i.reps.map(String))}).`))) : null, s.seen_note ? h("p.small.dim", `Your model thought this was ${s.seen_note}.`) : null, s.coach ? h("p", s.coach) : s.status !== "done" ? h("p.small.dim", "Your model is still looking at it…") : null,
    h("div.row", h("button.link.small", { onclick: () => pictures(s) }, "Pictures"), h("button.link.small", { onclick: async (e) => { const b = e.currentTarget; if (await ask("Delete this set?", "Its counts and pictures go too.", "Delete it")) { await run(b, () => del(`/api/workouts/${s.id}`)); load(); } } }, "Delete"))); };
  async function pictures(s) {
    const box = h("div", waiting());
    dialog(`${s.summary.label}, rep by rep`, box, { wide: true });
    const full = await api(`/api/workouts/${s.id}`).catch(() => null), xs = full?.frames || [];
    fill(box, xs.length ? h("div.frames", xs.map((f) => { const r = s.summary.reps.find((x) => x.n === f.rep) || { flags: [] }, c = h("canvas"); const img = new Image(); img.onload = () => bones(c, img, f.landmarks, r.flags.flatMap((x) => x.joints)); img.src = `/api/workouts/${s.id}/frames/${f.rep}`; return h("figure", c, h("figcaption.small", h("b", `Rep ${f.rep}. `), r.flags.map((x) => x.say).join(", ") || "Good, for comparison.")); })) : h("p.dim", "No pictures were kept for this set."));
  }
  load();
  return { el, refresh: load };
}
function bones(c, img, lm, hot) {
  c.width = img.width; c.height = img.height; const g = c.getContext("2d"), bad = new Set(hot);
  g.drawImage(img, 0, 0); g.lineWidth = Math.max(3, img.width / 160); g.lineCap = "round";
  for (const [a, b] of BONES) { const A = lm?.[a], B = lm?.[b]; if (!A || !B || (A.visibility ?? 1) < .5 || (B.visibility ?? 1) < .5) continue; g.strokeStyle = bad.has(a) && bad.has(b) ? "#ff5a48" : "#fff"; g.beginPath(); g.moveTo(A.x * c.width, A.y * c.height); g.lineTo(B.x * c.width, B.y * c.height); g.stroke(); }
}
