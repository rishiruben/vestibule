import { h, api, post, putJson, del, fill, part, run, ask, dialog, toast, waiting, problem, empty, choose, field, cap } from "../lib.js";
import { boxes } from "../boxes.js";
import { refreshState } from "../main.js";

export default function plants() {
  const el = h("div.narrower", waiting());
  let d, rows, past;
  async function load() {
    try {
      d = await api("/api/plants");
      if (!rows) {
        const a = h("div"), b = h("div");
        fill(el, h("div.head", h("div", h("h1", "Plants"), h("p", "Say how often each one likes water. A camera that can see it also compares its leaves with how it usually looks.")), d.cameras.length ? h("button.btn.main", { onclick: () => edit(null) }, "Add a plant") : null), a, b);
        rows = part(a); past = part(b);
      }
      rows(d.plants.map((p) => ({ ...p, last_seen: 0 })), () => (d.plants.length ? h("ul.rules.plants", [...d.plants].sort((a, b) => b.needs_water - a.needs_water || (a.next_watering || "~").localeCompare(b.next_watering || "~")).map(row)) : d.cameras.length ? empty("No plants yet", "Add one that a camera can see. You’ll be told when it’s time to water it.", h("button.btn.main", { onclick: () => edit(null) }, "Add a plant")) : empty("Add a camera first", "A plant belongs to the camera that can see it.", h("a.btn.main", { href: "#/settings/cameras" }, "Add a camera"))));
      past(d.recent, () => (d.recent.length ? h("section.sect", h("h2", "Lately"), h("ul.things", d.recent.slice(0, 10).map((e) => h("li", h("div.line", h("span.what", cap(e.text)), h("span.dim", cap(e.room)), h("span.where", e.when.replace("today at ", ""))))))) : null));
    } catch (e) { if (!rows) fill(el, problem(e, load)); }
  }
  const day = (iso) => { const ms = new Date(iso) - new Date(d.now), n = Math.ceil(ms / 864e5); return n <= 0 ? "today" : n === 1 ? "tomorrow" : `in ${n} days`; };
  const LEAVES = { good: "Leaves look as usual", "learning what's usual": "Still learning how it usually looks", "worse than usual": "Leaves look worse than usual" };
  const row = (p) => h("li", h("div.grow", h("h3", p.name), h("p", p.needs_water ? h("b.ink", `Needs water${p.water_why ? `. ${cap(p.water_why.replace(/^due: /, ""))}` : ""}`) : p.next_watering ? `Water it ${day(p.next_watering)}` : "No watering schedule"), h("p.small.dimmer", [cap(p.room), d.checking ? LEAVES[p.leaves] || cap(p.leaves) : null].filter(Boolean).join(". "))),
    h("div.row", h("button.btn.small", { onclick: () => edit(p) }, "Edit"), h("button.btn.small", { class: p.needs_water ? "main" : "", onclick: (e) => run(e.currentTarget, () => post(`/api/plants/${p.id}/watered`), `Noted: ${p.name} was watered`).then(() => { load(); refreshState(); }) }, "I watered it")));
  function edit(p) {
    const name = h("input", { value: p?.name || "", maxlength: 60, placeholder: "Monstera", autocomplete: "off" }), days = h("input", { type: "number", min: .5, max: 120, step: .5, value: p ? p.water_every_days ?? "" : 7 }), spot = h("div"), err = h("p.formerr", { role: "alert" });
    let cam = p?.camera_id || d.cameras[0].id, b;
    const show = (now) => { b = boxes(cam, now); fill(spot, h("div.field", h("div.lab", "Where in the picture?"), h("div.hint", "Drag a box around the plant. Without one, the whole picture is looked at."), b.el)); };
    const dlg = dialog(p ? `Edit ${p.name}` : "Add a plant", h("form.stack", { onsubmit: async (e) => {
      e.preventDefault(); err.textContent = "";
      try { const body = { name: name.value, camera_id: cam, box: b.value[0] || null, water_every_days: days.value ? Number(days.value) : null, enabled: true }; await (p ? putJson(`/api/plants/${p.id}`, body) : post("/api/plants", body)); dlg.close(); toast(p ? "Saved" : "Added"); load(); } catch (x) { err.textContent = x.message; }
    } }, field("Name", name), field("Water every … days", days, "Leave it empty to go by its looks only."), field("Which camera sees it?", choose(d.cameras.map((c) => [c.id, `${c.name}, ${c.room}`]), cam, { onchange: (e) => { cam = e.target.value; show([]); } })), spot, err,
      h("div.row.split", h("button.btn.main", p ? "Save" : "Add it"), p ? h("button.btn.danger", { type: "button", onclick: async () => { if (await ask(`Remove ${p.name}?`, "Its watering history goes too.", "Remove it")) { await run(null, () => del(`/api/plants/${p.id}`), "Removed"); dlg.close(); load(); refreshState(); } } }, "Remove") : null)), { wide: true });
    show(p?.box ? [p.box] : []);
  }
  load();
  return { el, refresh: (c) => { if (c.has("events")) load(); } };
}
