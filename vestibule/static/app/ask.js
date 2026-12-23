// Ask the home a question, or hear what one agent would answer. The answer comes with the moments it rests on.
import { h, post, fill, cap, waiting, plural } from "./lib.js";

export function askBox(tries, as) {
  const name = as ? `Ask what ${as.name} would say` : "Ask about your home";
  const input = h("input", { type: "text", id: "ask", "aria-label": name, placeholder: name, autocomplete: "off", enterkeyhint: "search", maxlength: 300 });
  const out = h("div.answer", { "aria-live": "polite" });
  const go = async (e) => {
    e?.preventDefault();
    const question = input.value.trim();
    if (!question) { input.focus(); return; }
    btn.setAttribute("aria-busy", "true");
    fill(out, waiting(0, 0));
    try { const a = await post("/api/ask", { question, ...(as ? { as: as.id } : {}) }); fill(out, as ? theirs(a, as) : yours(a), h("button.link.small", { onclick: clear }, "Clear")); } catch (err) { fill(out, h("p.bad", err.message)); } finally { btn.removeAttribute("aria-busy"); }
  };
  const clear = () => { fill(out); input.value = ""; input.focus(); };
  const btn = h("button.btn.main", "Ask");
  const chips = h("div.tries", tries.map((t) => h("button.link", { type: "button", onclick: () => { input.value = t; go(); } }, t)));
  return h("div.askbox", h("form", { onsubmit: go }, input, btn), chips, out);
}

const plainText = (s) => s.replace(/\s*\[[A-Z]\d+(?:\s*,\s*[A-Z]\d+)*\]/g, "");
const basis = (xs, glass) => (xs.length ? h("details", h("summary", `Based on ${xs.length === 1 ? "one moment" : `${xs.length} moments`}`), h("ul.facts", xs.map((t) => h("li", glass ? h("span.glass", cap(t)) : cap(t))))) : null);

function yours(a) {
  const cited = new Set(a.citations), facts = (cited.size ? a.facts.filter((f) => cited.has(f.id)) : a.facts).slice(0, 8);
  return [h("p.reply", plainText(a.answer)), a.warnings?.length ? h("p.small.dim", a.warnings.join(" ")) : null, basis(facts.map((f) => f.text))];
}
function theirs(a, as) {
  const n = a.held.reduce((t, g) => t + g.items.length, 0);
  return [a.refused ? h("p.reply", h("span.held.show", "No answer"), h("small.dim", ` ${a.refused}`)) : h("p.reply", h("span.glass", plainText(a.answer))), a.refused ? null : basis(a.sources, true),
    n ? h("details", h("summary", `${plural(n, "thing")} held back, which ${as.name} isn’t told`), h("ul.facts", a.held.flatMap((g) => g.items.map((i) => h("li", h("span.held", { tabindex: 0 }, `${i.text}${i.room ? `, ${i.room}` : ""}${i.when ? `, ${i.when}` : ""}`), h("small", ` ${g.label}`)))))) : null];
}
