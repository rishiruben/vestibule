// The day as a list. A line is a visit, a pet or one thing that happened; it opens into the changes
// it's made of, with their pictures and a way to correct them.
import { h, api, post, fill, dialog, toast, run, cap, icon, list, waiting } from "./lib.js";

export function span(m) {
  if (m.type === "event" || (m.until && m.until === m.time)) return m.time;
  if (!m.until) return m.began_before ? "all day" : `since ${m.time}`;
  if (m.began_before) return `until ${m.until}`;
  const [a, pa] = m.time.split(" "), [b, pb] = m.until.split(" ");
  return pa === pb ? `${a} – ${b} ${pb}` : `${a} ${pa} – ${b} ${pb}`;
}

export function said(m, as) {
  if (!as) return m.text;
  if (m.sees === "all") return h("span.glass", m.as_text);
  if (m.sees === "none") return h("span.held", { tabindex: 0, "aria-label": `Hidden from ${as.name}: ${m.text}` }, m.text);
  return [h("span.glass", m.as_text), " ", h("span.held", { tabindex: 0, "aria-label": `Hidden from ${as.name}: ${m.hidden_text}` }, m.hidden_text)];
}

export function momentList(moments, { as, pets = {}, q = "", rooms = true, id = "m", onchange } = {}) {
  return h("ol.moments", { class: rooms ? "" : "oneroom" }, moments.map((m) => {
    const key = `${id}-${m.events[0] ?? m.start ?? m.text}`, more = h("div.changes", { hidden: true });
    const open = async (e) => {
      const b = e.currentTarget, on = more.hidden;
      more.hidden = !on;
      b.setAttribute("aria-expanded", String(on));
      if (on && !more.children.length) {
        fill(more, waiting());
        try { const d = await api(`/api/changes?ids=${m.events.join(",")}${q}`); fill(more, changeList(d.changes, as, onchange), m.at && h("p.small", h("a", { href: `#/day/${m.at}` }, "See the home at that moment"))); } catch (err) { fill(more, h("p.bad", err.message)); }
      }
    };
    return h("li", { "data-id": key, "data-a": m.a, "data-b": m.b, class: as ? `s-${m.sees}` : "" },
      h("button.line", { "data-key": key, "aria-expanded": "false", onclick: open, disabled: !m.events.length },
        h("time", span(m)), h("span.what", m.alert && h("span.bell", { title: "One of your alerts" }, icon.bell(), h("span.vh", "Alert: ")), said(name(m, pets), as), as && m.why?.length ? h("small", m.why.join(", ")) : null), rooms && h("span.where", cap(m.room)), m.pictures?.length ? h("span.pic", { title: "Has a picture" }, icon.picture()) : h("span.pic")), more);
  }));
}
// With your own names for the pets, and who was along: "2 people cooking, with Biscuit".
const name = (m, pets) => ({ ...m, text: (m.type === "pet" && pets[m.pet] ? m.text.replace(new RegExp(`^${m.pet}`, "i"), pets[m.pet]) : m.text) + (m.with?.length ? `, with ${list(m.with.map((k) => pets[k] || `the ${k}`))}` : "") });

function changeList(changes, as, onchange) {
  const seen = new Set();
  return h("ul", changes.map((c) => {
    const pic = c.picture && !seen.has(c.picture) ? (seen.add(c.picture), h("button.shot", { "aria-label": `Picture from ${c.time}`, onclick: () => showPicture(c, as) }, h("img", { src: `/api/frames/${c.picture}`, alt: "", loading: "lazy" }))) : null;
    return h("li", h("time", c.time), h("div", as ? (c.sees ? h("span.glass", c.text) : [h("span.held", { tabindex: 0 }, c.text), h("small", c.why)]) : c.text, pic),
      !as && c.fixable ? h("button.link.small", { onclick: () => fix(c, onchange) }, "Wrong?") : null);
  }));
}

export function showPicture(c, as) {
  const img = h("img", { src: `/api/frames/${c.picture}`, alt: `${c.camera} at ${c.time}` }), note = h("p.small.dim", `${c.camera}, ${c.time}. Only you see it like this.`);
  const both = h("button.btn.small", { onclick: (e) => run(e.currentTarget, async () => {
    const r = await fetch(`/api/frames/${c.picture}/redacted`);
    if (!r.ok) { note.textContent = `An agent wouldn’t get this picture: ${(await r.json()).reason || "it can’t be blurred safely"}.`; return; }
    img.src = URL.createObjectURL(await r.blob());
    note.textContent = "This is what an agent with pictures gets, and no agent gets more than this.";
    both.remove();
  }) }, "Show what an agent would get");
  dialog(cap(c.text), [h("div.picture", img), note, h("div.row", both)], { wide: true });
}

function fix(c, onchange) {
  const isPet = c.kind.startsWith("pet"), input = h("input", { value: "", placeholder: isPet ? "dog" : "phone charger", maxlength: 60, autocomplete: "off" });
  const send = (body, path = "correct") => async (e) => { e.preventDefault?.(); const r = await run(e.submitter || e.currentTarget, () => post(`/api/events/${c.id}/${path}`, body)); if (r) { d.close(); toast(path === "remove" ? "Deleted" : path === "confirm" ? "Noted" : "Fixed, and remembered for this camera"); onchange?.(); } };
  const form = h("form.row", { onsubmit: (e) => (input.value.trim() ? send({ right: input.value.trim() })(e) : e.preventDefault()) }, h("div.grow", input), h("button.btn.main", "Save"));
  const d = dialog(`“${c.text}”`, [
    c.picture && h("div.picture", h("img", { src: `/api/frames/${c.picture}`, alt: "" })),
    h("div.field", h("label", { for: (input.id = "fixit") }, `The ${c.subject} was really a…`), h("div.hint", "The next time this camera sees the same thing, it’s called this too."), form),
    h("div.row", c.checkable && h("button.btn.small", { onclick: send({}, "confirm") }, "It was right"), h("button.btn.small", { onclick: send({ nothing: true }) }, "Nothing was there"), h("button.btn.small.danger", { onclick: send({}, "remove") }, "Delete this line"))]);
  input.focus();
}
