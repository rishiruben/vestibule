import { h, api, putJson, fill, part, run, waiting, problem, empty, cap, toast, $ } from "../lib.js";
import { showPicture } from "../moments.js";

export default function things() {
  const el = h("div.narrower", waiting());
  let d, q = "", rows, watch, open = new Set();
  const box = h("input", { type: "search", "aria-label": "Find something", placeholder: "Find something", autocomplete: "off", oninput: () => { q = box.value.trim().toLowerCase(); draw(); } });
  async function load() {
    try {
      d = await api("/api/things");
      if (!rows) {
        const a = h("div"), b = h("div");
        fill(el, h("div.head", h("div", h("h1", "Things"), h("p", "Where things are, or were last seen, in any room with a camera."))), h("div.finder", box), b, a);
        rows = part(a); watch = part(b);
      }
      watch(d.watch, watching); draw();
    } catch (e) { if (!rows) fill(el, problem(e, load)); }
  }
  const draw = () => rows([d.things, q, [...open]], () => {
    const xs = d.things.filter((t) => !q || t.item.includes(q) || (t.where || "").includes(q) || t.room.includes(q));
    if (!d.things.length) return empty("Nothing noticed yet", "When a camera notices something being put down, picked up or moved, it’s listed here with where it was last seen.");
    return xs.length ? h("ul.things", xs.map(thing)) : h("p.dim", `No “${q}” has been seen in the last 30 days.`);
  });
  const thing = (t) => h("li", h("button.line", { "data-key": t.item, "aria-expanded": String(open.has(t.item)), onclick: () => { open.has(t.item) ? open.delete(t.item) : open.add(t.item); draw(); } },
    h("span.what", h("b", cap(t.item))), h("span", t.where ? `${cap(t.where)}, ${t.room}` : cap(t.room)), h("span.where", t.now ? "There now" : t.gone ? `Gone since ${ago(t.when)}` : `Seen ${ago(t.when)}`)),
    open.has(t.item) ? h("div.trail", t.frame ? h("button.shot", { "aria-label": `Picture of the ${t.item}`, onclick: () => showPicture({ picture: t.frame, text: t.item, camera: cap(t.room), time: t.when }) }, h("img", { src: `/api/frames/${t.frame}`, alt: "" })) : null, h("ul", t.trail.map((x) => h("li", h("time", ago(x.when)), h("span", x.text), h("span.dim", cap(x.room)))))) : null);
  const ago = (w) => w.replace("today at ", "");
  // The short list your model is told to look out for.
  const watching = () => {
    const input = h("input", { "aria-label": "Something to look out for", placeholder: "wallet", maxlength: 60, autocomplete: "off" });
    const save = async (list, e, said) => { const { profile } = await api("/api/household"); await run(e?.submitter || null, () => putJson("/api/household", { ...profile, watch: list }), said); await load(); };
    return h("section.watching", h("h2", "Always look out for"), h("div.row", d.watch.map((w) => h("span.tagged", cap(w), h("button", { "aria-label": `Stop looking out for ${w}`, onclick: () => save(d.watch.filter((x) => x !== w), null) }, "×"))),
      h("form.row", { onsubmit: (e) => { e.preventDefault(); const w = input.value.trim().toLowerCase(); if (w && !d.watch.includes(w)) save([...d.watch, w], e, `Your cameras look out for “${w}” from now on`); } }, h("div.other", input), h("button.btn.small", "Add"))));
  };
  load();
  return { el, refresh: (c) => { if (c.has("events") || c.has("now")) load(); } };
}
export { toast, $ };
