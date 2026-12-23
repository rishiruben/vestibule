// Could an agent work out when nobody's home from what it's told? Measured on your own home (guess.py), for
// access that's being chosen: it follows along while you tick.
import { h, post, fill, list, cap, KIND } from "./lib.js";
import { twin } from "./strip.js";

const name = (k) => (k === "pictures" ? "blurred pictures" : KIND[k].toLowerCase());

export function couldTell(access, { stop, folded } = {}) {
  const el = h("section.could", { "aria-live": "polite" });
  let timer, turn = 0, last = "";
  const load = async () => {
    const body = access(), key = JSON.stringify(body);
    if (key === last) return;
    const mine = ++turn;
    last = key;
    el.setAttribute("aria-busy", "true");
    try { const g = await post("/api/could-tell", body); if (mine === turn) fill(el, folded ? short(g) : whole(g)); } catch { if (mine === turn) { fill(el); last = ""; } } finally { if (mine === turn) el.removeAttribute("aria-busy"); }
  };
  el.update = (wait = 200) => { clearTimeout(timer); timer = setTimeout(load, wait); };

  const whole = (g) => [h("h3", "Could it tell when nobody’s home?"), ...told(g)];
  const short = (g) => (["yes", "partly"].includes(g.state) ? h("details", h("summary", `It isn’t told who’s home, but it could ${g.state === "yes" ? "mostly" : "sometimes"} work it out`), told(g)) : null);
  const told = (g) => {
    const known = g.state === "knows" && g.signs.find((s) => s.kind === "presence")?.without;
    return [h("p.reply", `${g.answer}. ${g.text}`),
      known ? h("p", known.state === "no" ? "If you stopped sharing that, it couldn’t work it out." : `If you stopped sharing that, it could still work out ${Math.round(known.told / 60)} of those hours from the rest.`) : null,
      g.state === "yes" || g.state === "partly" ? [
        twin(g.rows),
        h("ul.why", g.signs.map((s) => h("li", h("b", cap(name(s.kind))), h("span", s.words), h("span.without", h("small", "Without it"), s.without.text)))),
        stop && g.stop.length ? h("div.row", h("p", g.stop.length === g.signs.length && g.stop.length > 1 ? `Any of these gives it away. To keep it to yourself, stop sharing ${list(g.stop.map(name))}.` : `To keep it to yourself, stop sharing ${list(g.stop.map(name))}.`),
          h("button.btn.small", { type: "button", onclick: () => stop(g.stop) }, `Untick ${g.stop.length > 2 ? "them" : list(g.stop.map(name))}`)) : null,
        h("p.small.dim", "This goes by when things happen in your home, not by what they are. A suitcase in the hall says more than this can measure.")] : null];
  };
  return el;
}
