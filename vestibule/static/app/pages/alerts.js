import { h, inThe, api, putJson, del, fill, part, run, ask, dialog, toast, toggle, waiting, problem, empty, choose, field, pick, cap, list } from "../lib.js";
import { clock } from "./rules.js";

const WHAT = [["item_appeared", "Something appears or moves"], ["any_watch_item", "One of the things you always look out for"], ["room_activity", "Someone is there"], ["pet_event", "A pet is there"], ["plant_event", "A plant needs water or looks worse"], ["sensor_change", "A Home Assistant sensor changes"]];
const SUBJECT = { item_appeared: ["What?", "package, letter", "Leave it empty for anything."], pet_event: ["Which pet?", "dog", "Leave it empty for any."], plant_event: ["Which plant?", "monstera", "Leave it empty for all of them."], sensor_change: ["Which sensor?", "front door", "Leave it empty for all of them."] };
const subjects = (w) => w.params[w.kind === "pet_event" ? "pets" : "subjects"] || [];
export function sentence(w) {
  const p = w.params, s = subjects(w), rooms = p.rooms || [], where = rooms.length ? ` ${list(rooms.map(inThe), "or")}` : "";
  const what = { item_appeared: `${s.length ? cap(list(s, "or")) : "Anything"} appears or moves${where}`, any_watch_item: `Something you look out for turns up${where}`, room_activity: `Someone is ${where ? where.trim() : "in any room"}`, pet_event: `${s.length ? `The ${list(s, "or")}` : "A pet"} is ${where ? where.trim() : "in any room"}`, plant_event: `${s.length ? cap(list(s, "or")) : "A plant"} needs water or looks worse`, sensor_change: `${s.length ? cap(list(s, "or")) : "A sensor"} changes${where}` }[w.kind];
  return `${what}${p.start && p.end ? `, between ${clock(p.start)} and ${clock(p.end)}` : ""}.`;
}

export default function alerts() {
  const el = h("div.narrower", waiting());
  let d, a, list1, list2;
  async function load() {
    try {
      [d, a] = await Promise.all([api("/api/watchers"), api("/api/alerts?hours=168")]);
      if (!list1) {
        const x = h("div"), y = h("div");
        fill(el, h("div.head", h("div", h("h1", "Alerts"), h("p", "Pick what you want to hear about. Alerts show up here and on Home, and can go to your phone through Home Assistant.")), h("button.btn.main", { onclick: () => edit(null) }, "New alert")), x, y);
        list1 = part(x); list2 = part(y);
      }
      list1(d.watchers, () => (d.watchers.length ? h("ul.rules", d.watchers.map((w) => h("li", { class: w.enabled ? "" : "off" }, h("div.grow", h("h3", w.name), h("p", sentence(w)), w.webhook_url ? h("p.small.dimmer", `Also sent to ${w.webhook_url}`) : null), h("div.row", h("button.btn.small", { onclick: () => edit(w) }, "Edit"), toggle(w.name, w.enabled, (on) => save({ ...w, enabled: on }))))))
        : empty("No alerts yet", "For example: tell me when a package is on the porch, or when someone is in the garage at night.", h("button.btn.main", { onclick: () => edit(null) }, "New alert"))));
      list2(a.alerts, () => h("section.sect", h("h2", "The last 7 days"), a.alerts.length ? h("ul.things", a.alerts.map((x) => h("li", h("div.line", h("span.what", x.text.split(": ")[0]), h("span.dim", said(x)), h("span.where", x.when.replace("today at ", "")))))) : h("p.dim", "Nothing set off an alert.")));
    } catch (e) { if (!list1) fill(el, problem(e, load)); }
  }
  const said = (x) => cap(x.text.slice(x.text.indexOf(": ") + 2)).replace(/ in ([a-z ]+)$/, ", $1");
  const save = async (w) => { await putJson(`/api/watchers/${w.id}`, w); await load(); };
  function edit(w) {
    let kind = w?.kind || "item_appeared";
    const p = w?.params || {}, name = h("input", { value: w?.name || "", maxlength: 60, placeholder: "Package on the porch", autocomplete: "off" }), subs = h("div"), err = h("p.formerr", { role: "alert" }), start = h("input", { type: "time", value: p.start || "" }), end = h("input", { type: "time", value: p.end || "" }), hook = h("input", { value: w?.webhook_url || "", placeholder: "http://192.168.1.20:8123/api/webhook/…", autocomplete: "off" });
    const show = () => { const s = SUBJECT[kind]; fill(subs, s ? field(s[0], h("input", { value: w?.kind === kind ? subjects(w).join(", ") : "", placeholder: s[1], autocomplete: "off" }), s[2]) : null); };
    const rooms = d.rooms.map((r) => pick(cap(r), { value: r, checked: (p.rooms || []).includes(r) }));
    const submit = async (e) => {
      e.preventDefault(); err.textContent = "";
      if (!!start.value !== !!end.value) { err.textContent = "Fill in both times, or neither."; return; }
      const s = (subs.querySelector("input")?.value || "").split(",").map((x) => x.trim().toLowerCase()).filter(Boolean), r = rooms.map((x) => x.querySelector("input")).filter((i) => i.checked).map((i) => i.value);
      const params = { ...(r.length ? { rooms: r } : {}), ...(s.length ? { [kind === "pet_event" ? "pets" : "subjects"]: s } : {}), ...(start.value ? { start: start.value, end: end.value } : {}), ...(p.cameras ? { cameras: p.cameras } : {}), ...(p.states && kind === "sensor_change" ? { states: p.states } : {}), ...(p.activities && kind === "room_activity" ? { activities: p.activities } : {}) };
      const made = { id: w?.id || `alert-${Date.now().toString(36)}`, kind, params, enabled: w?.enabled ?? true, cooldown_s: w?.cooldown_s ?? 300, webhook_url: hook.value.trim() };
      made.name = name.value.trim() || sentence(made).replace(/\.$/, "");
      try { await save(made); dlg.close(); toast(w ? "Alert changed" : "You’ll hear about it"); } catch (x) { err.textContent = x.message; }
    };
    const dlg = dialog(w ? "Edit alert" : "New alert", h("form.stack", { onsubmit: submit }, field("Tell me when", choose(WHAT, kind, { onchange: (e) => { kind = e.target.value; show(); } })), subs, h("fieldset", h("legend", "Where?"), h("div.hint.small.dim", "Tick none for anywhere."), h("div.ticks", rooms)),
      h("fieldset", h("legend", "Only between"), h("div.row", start, h("span", "and"), end, h("span.small.dim", "Leave it empty for any time."))), field("Call it", name), h("details", { open: !!w?.webhook_url }, h("summary", "Send it somewhere too"), h("div.pad", field("Webhook on your home network", hook, "For example a Home Assistant webhook that notifies your phone."))), err,
      h("div.row.split", h("button.btn.main", w ? "Save" : "Add the alert"), w ? h("button.btn.danger", { type: "button", onclick: async () => { if (await ask("Delete this alert?", "Past alerts stay in the list.", "Delete it")) { await run(null, () => del(`/api/watchers/${w.id}`), "Alert deleted"); dlg.close(); load(); } } }, "Delete") : null)));
    show();
  }
  load();
  return { el, refresh: (c) => { if (c.has("alerts")) load(); } };
}
