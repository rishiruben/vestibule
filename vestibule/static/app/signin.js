// A new phone or laptop: a one-time code from the resident turns into a cookie.
import { h, fill } from "./lib.js";
import { brand } from "./brand.js";

const main = document.getElementById("main"), err = h("p.formerr", { role: "alert" });
const input = h("input", { id: "code", type: "text", autocomplete: "one-time-code", autocapitalize: "characters", spellcheck: "false", maxlength: 14, placeholder: "ABCDE-12345", class: "code" });
const btn = h("button.btn.main", "Sign in");

async function go(code) {
  err.textContent = ""; btn.setAttribute("aria-busy", "true");
  try {
    const r = await fetch("/api/sign-in", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ code }) }), d = await r.json().catch(() => ({}));
    if (r.ok) { location.replace("/"); return; }
    err.textContent = `${(d.error || "That didn’t work").replace(/^./, (c) => c.toUpperCase())}.`;
  } catch { err.textContent = "Vestibule isn’t answering. Is this device on your home network?"; }
  btn.removeAttribute("aria-busy");
  form(); input.select();
}
const form = () => { if (!input.isConnected) fill(main, brand(), h("h1", "Sign in on this device"), h("p.lead", "On the computer Vestibule runs on, open Settings, then Phones and laptops, and add a device. It shows a code that works once, for ten minutes."),
  h("form.stack", { onsubmit: (e) => { e.preventDefault(); if (input.value.trim()) go(input.value); else input.focus(); } }, h("div.field", h("label", { for: "code" }, "The code"), input), err, h("div.row", btn)),
  h("p.small.dim", "No screen on that computer? Run ", h("code", "vestibule device add"), " there.")); };

const code = decodeURIComponent(location.hash.slice(1));
if (code) history.replaceState(null, "", location.pathname);      // a used code shouldn't stay in the address bar
fetch("/api/state").then((r) => {
  if (r.ok) { location.replace("/"); return; }
  form();
  if (code) { input.value = code; go(code); } else input.focus();
}, form);
