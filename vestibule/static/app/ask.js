// Ask the home a question, or hear what one agent would answer. The answer comes with the moments it rests on.
import { h, api, post, fill, cap, waiting, plural } from "./lib.js";
import { strip } from "./strip.js";
import { showPicture } from "./moments.js";
import { offer } from "./tell.js";
import { lookNow } from "./look.js";

export function askBox(tries, as) {
  const name = as ? `Ask what ${as.name} would say` : "Ask about your home";
  const input = h("input", { type: "text", id: "ask", "aria-label": name, placeholder: name, autocomplete: "off", enterkeyhint: "search", maxlength: 300 });
  const out = h("div.answer", { "aria-live": "polite" });
  let chain = [];                                  // the questions "and yesterday?" leans on
  const go = async (e) => {
    e?.preventDefault();
    const question = input.value.trim();
    if (!question) { input.focus(); return; }
    btn.setAttribute("aria-busy", "true");
    fill(out, waiting(0, 0));
    // An answer from the record is there at once. If not, it's the model's turn.
    const slow = setTimeout(() => out.append(h("p.small.dim", "The record has no exact answer to this one, so your model is working on it. That can take half a minute.")), 1500);
    try {
      const a = await post("/api/ask", { question, ...(as ? { as: as.id } : { after: chain }) });
      chain = a.chain || [];
      fill(out, h("p.asked.small.dim", question), as ? theirs(a, as) : a.alert ? offer(a.alert) : a.look ? lookNow(a.look) : yours(a), h("div.tries", (a.next || []).map(chip), h("button.link", { type: "button", onclick: clear }, "Clear")));
      input.value = "";
    } catch (err) { fill(out, h("p.bad", err.message)); } finally { clearTimeout(slow); btn.removeAttribute("aria-busy"); }
  };
  const chip = (t) => h("button.link", { type: "button", onclick: () => { input.value = t; go(); } }, t);
  const clear = () => { fill(out); chain = []; input.value = ""; input.focus(); };
  const btn = h("button.btn.main", "Ask");
  return h("div.askbox", h("form", { onsubmit: go }, input, btn), h("div.tries", tries.map(chip)), out);
}

const plainText = (s) => s.replace(/\s*\[[A-Z]\d+(?:\s*,\s*[A-Z]\d+)*\]/g, "");
const basis = (xs, glass, pics) => (xs.length ? h("details", { ontoggle: (e) => { if (e.target.open && pics && !pics.children.length) pics.load(); } }, h("summary", `Based on ${xs.length === 1 ? "one moment" : `${xs.length} moments`}`), h("ul.facts", xs.map((t) => h("li", glass ? h("span.glass", cap(t)) : cap(t)))), pics) : null);

// The pictures of the moments an answer rests on.
function pictures(ids) {
  const el = h("div.shots");
  el.load = async () => {
    const { changes } = await api(`/api/changes?ids=${ids.join(",")}`).catch(() => ({ changes: [] })), seen = new Set();
    fill(el, changes.filter((c) => c.picture && !seen.has(c.picture) && seen.add(c.picture)).slice(0, 4).map((c) => h("button.shot", { "aria-label": `Picture from ${c.time}`, onclick: () => showPicture(c) }, h("img", { src: `/api/frames/${c.picture}`, alt: "", loading: "lazy" }), h("small", c.time))));
  };
  return el;
}

const reply = (a, wrap = (x) => x) => (a.lines?.length ? [h("p.reply", wrap(a.head)), h("ul.telling", a.lines.map((t) => h("li", wrap(t))))] : h("p.reply", wrap(plainText(a.answer))));

function yours(a) {
  const cited = new Set(a.citations), facts = (cited.size ? a.facts.filter((f) => cited.has(f.id)) : a.facts).slice(0, 12);
  const ids = facts.filter((f) => f.id[0] === "E").map((f) => f.id.slice(1)), pics = ids.length ? pictures(ids) : null, few = facts.length <= 2;
  if (few && pics) pics.load();                    // one or two moments: their pictures are part of the answer
  return [reply(a), strip(a.strip), few ? pics : null, a.source === "model" ? h("p.small.dim", `Your model put this into words. ${a.warnings.length ? a.warnings.join(" ") : "It can get things wrong, so check what it’s based on."}`) : null,
    a.lines.length || (few && a.source === "record") ? null : basis(facts.map((f) => f.text), false, few ? null : pics)];
}
function theirs(a, as) {
  const n = a.held.reduce((t, g) => t + g.items.length, 0), glass = (x) => h("span.glass", x);
  return [a.refused ? h("p.reply", h("span.held.show", "No answer"), h("small.dim", ` ${a.refused}`)) : [reply(a, glass), strip(a.strip, { glass: true })], a.refused || a.lines?.length ? null : basis(a.sources, true),
    n ? h("details", h("summary", `${plural(n, "thing")} held back, which ${as.name} isn’t told`), h("ul.facts", a.held.flatMap((g) => g.items.map((i) => h("li", h("span.held", { tabindex: 0 }, `${i.text}${i.room ? `, ${i.room}` : ""}${i.when ? `, ${i.when}` : ""}`), h("small", ` ${g.label}`)))))) : null];
}
