// A look, right now: the picture at once, and below it what your model makes of it. Only for you, and nothing is kept.
import { h, api, post, fill, cap, dialog, inThe, waiting } from "./lib.js";

const SAID = { yes: "Your model says yes.", no: "Your model says no.", unsure: "Your model can’t tell from this picture.", nothing: "Your model gave no answer." };
const words = (s) => (s.says === "missing" ? `Your model doesn’t see a ${s.text} here.` : s.says === "words" ? `Your model says: “${s.text}”` : SAID[s.says]);

// `l`: { question, nowhere, note, camera, rooms }, from /api/ask or from a room on the plan.
export function lookNow(l) {
  const el = h("div.look");
  let turn = 0;                                    // only the latest look may still write here
  const elsewhere = (now, text) => { const xs = l.rooms.filter((r) => r.camera !== now); return xs.length ? h("div.tries", text && h("span", text), xs.slice(0, 8).map((r) => h("button.link", { type: "button", onclick: () => go(r) }, cap(r.room)))) : null; };
  async function go(r) {
    const mine = ++turn;
    fill(el, h("p.reply", `Looking ${inThe(r.room)}…`), h("div.glimpse", waiting("tall")));
    try {
      const x = await post("/api/look", { camera: r.camera, question: l.question || "" }), src = `/api/look/${x.id}/picture`, said = h("div.said", { "aria-live": "polite" });
      if (mine !== turn) return;
      fill(el, h("p.reply", `${cap(inThe(x.room))}, ${x.taken || "right now"}`),
        h("button.glimpse", { type: "button", "aria-label": "Show it larger", onclick: () => dialog(cap(x.room), [h("div.picture", h("img", { src, alt: `What ${x.name} sees` })), h("p.small.dim", `${x.name}, ${x.taken || "just now"}. This picture isn’t kept.`)], { wide: true }) }, h("img", { src, alt: `What ${x.name} sees` })),
        l.note && h("p.small.dim", l.note), said, elsewhere(r.camera, "Look somewhere else:"));
      if (!x.reading) return;
      fill(said, h("span.spin"), h("span.dim", "Your model is looking too"));
      for (let i = 0; i < 12; i++) {
        const a = await api(`/api/look/${x.id}`);
        if (mine !== turn || !el.isConnected) return;
        if (a.done) { fill(said, h("p", h("b", words(a.said)), h("span.small.dim", " Go by the picture: a small model gets this wrong at times."))); return; }
      }
      fill(said, h("p.dim", "Your model is taking too long. The picture is what counts."));
    } catch (e) { if (mine === turn) fill(el, h("p.reply", e.message), elsewhere(r.camera, "Look somewhere else:")); }
  }
  const first = l.rooms.find((r) => r.camera === l.camera);
  if (first) go(first); else fill(el, h("p.reply", l.nowhere || "Which room shall I look in?"), elsewhere(null, l.nowhere && l.rooms.length ? "Look somewhere else:" : ""));
  return el;
}
