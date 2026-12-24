// Alerts in your own words. What a sentence was taken to mean is shown as you type, with how often it would
// have gone off here, so nothing is saved that you haven't seen.
import { h, post, putJson, fill, run } from "./lib.js";
import { strip } from "./strip.js";

export const keep = (a, id, hook) => putJson(`/api/watchers/${id || `alert-${Date.now().toString(36)}`}`, { kind: "told", sentence: a.sentence, ...(hook === undefined ? {} : { webhook_url: hook }) });
export const heard = (a) => [h("p.reply", `${a.words}.`), a.note ? h("p.small.dim", a.note) : null, h("p.small.dim", a.tried.text), strip(a.tried.strip)];

// An alert that was asked for in the ask box.
export function offer(a) {
  if (a.unclear) return [h("p.reply", "That sounds like an alert, but it isn’t clear yet."), h("p.dim", a.unclear.replace(/^That isn’t clear yet\. /, "")), h("p", h("a", { href: "#/alerts" }, "Make one on the Alerts page"))];
  const end = h("div.row", a.have ? h("p", "You already have this alert. ", h("a", { href: "#/alerts" }, "See your alerts")) : h("button.btn.main", { type: "button", onclick: async (e) => {
    if (await run(e.currentTarget, () => keep(a))) fill(end, h("p", "Added. ", h("a", { href: "#/alerts" }, "See your alerts")));
  } }, "Add this alert"));
  return [heard(a), end];
}

// The line you type an alert on. `hook`, when given, is a function with the address to send it to as well.
export function sayIt({ value = "", id, hook, button = "Add this alert", onsaved, instead }) {
  const input = h("input", { type: "text", value, maxlength: 200, autocomplete: "off", enterkeyhint: "done", placeholder: "if the dog hasn’t eaten by 9 am", id: `alert-line${id ? `-${id}` : ""}` });
  const out = h("div.heard", { "aria-live": "polite" });
  let timer, late, turn = 0, got = null;
  const show = (a) => {
    if (a.unclear) return fill(out, h("p.dim", a.unclear), instead ? h("button.link", { type: "button", onclick: instead }, "Fill in a form instead") : null);
    const mine = a.have && a.have !== id;
    return fill(out, heard(a), h("div.row", mine ? h("p", "You already have this alert.") : h("button.btn.main", button)));
  };
  const read = async (now) => {
    const text = input.value.trim(), mine = ++turn;
    clearTimeout(late);
    if (!text) { got = null; fill(out); return null; }
    if (got?.sentence !== text) {
      out.setAttribute("aria-busy", "true");
      try { got = await post("/api/alerts/read", { text }); } catch (e) { got = { sentence: "", unclear: e.message }; }
      if (mine !== turn) return null;
      out.removeAttribute("aria-busy");
    }
    // Half a sentence is never clear. Say so only once the typing stops.
    if (got.unclear && !now) late = setTimeout(() => mine === turn && show(got), 900); else show(got);
    return got;
  };
  const form = h("form.sayit", { onsubmit: async (e) => {
    e.preventDefault();
    const seen = got?.sentence === input.value.trim() && !got.unclear, a = await read(true);
    if (!seen || !a || (a.have && a.have !== id)) return;
    if (await run(form.querySelector(".btn.main"), () => keep(a, id, hook?.()))) { input.value = ""; got = null; fill(out); onsaved?.(a); }
  } }, h("label", { for: input.id }, "Tell me"), input, out);
  input.addEventListener("input", () => { clearTimeout(timer); clearTimeout(late); timer = setTimeout(read, 300); });
  form.write = (text) => { input.value = text; input.focus({ preventScroll: true }); read(true); };
  if (value) read(true);
  return form;
}

// What went off: "Biscuit hasn’t been seen eating by 9 am", or the name of an older alert and what it was.
export const whatWentOff = (a) => { const i = a.text.indexOf(": "); return i > 0 ? { what: a.text.slice(0, i), how: a.text.slice(i + 2) } : { what: a.text.replace(/\.$/, ""), how: "" }; };
