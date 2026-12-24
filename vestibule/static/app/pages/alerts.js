import { h, inThese, api, putJson, del, fill, part, run, ask, dialog, toast, toggle, waiting, problem, choose, field, pick, cap, list, times } from "../lib.js";
import { clock } from "./rules.js";
import { sayIt, whatWentOff } from "../tell.js";

const WHAT = [["item_appeared", "Something appears or moves"], ["any_watch_item", "One of the things you always look out for"], ["room_activity", "Someone is there"], ["pet_event", "A pet is there"], ["plant_event", "A plant needs water or looks worse"], ["sensor_change", "A Home Assistant sensor changes"]];
const NOTE = { withheld: "Not sent on: a house rule keeps it in the house.", failed: "It couldn’t be sent on. The address didn’t answer." };
const SUBJECT = { item_appeared: ["What?", "package, letter", "Leave it empty for anything."], pet_event: ["Which pet?", "dog", "Leave it empty for any."], plant_event: ["Which plant?", "monstera", "Leave it empty for all of them."], sensor_change: ["Which sensor?", "front door", "Leave it empty for all of them."] };
const subjects = (w) => w.params[w.kind === "pet_event" ? "pets" : "subjects"] || [];
export function sentence(w) {
  const p = w.params, s = subjects(w), rooms = p.rooms || [], where = rooms.length ? ` ${inThese(rooms, "or")}` : "";
  const what = { item_appeared: `${s.length ? cap(list(s, "or")) : "Anything"} appears or moves${where}`, any_watch_item: `Something you look out for turns up${where}`, room_activity: `Someone is ${where ? where.trim() : "in any room"}`, pet_event: `${s.length ? `The ${list(s, "or")}` : "A pet"} is ${where ? where.trim() : "in any room"}`, plant_event: `${s.length ? cap(list(s, "or")) : "A plant"} needs water or looks worse`, sensor_change: `${s.length ? cap(list(s, "or")) : "A sensor"} changes${where}` }[w.kind];
  return `${what}${p.start && p.end ? `, between ${clock(p.start)} and ${clock(p.end)}` : ""}.`;
}

export default function alerts(ctx) {
  const el = h("div.narrower", waiting());
  let d, a, say, ideas, list1, list2;
  async function load() {
    try {
      [d, a] = await Promise.all([api("/api/watchers"), api("/api/alerts?hours=168")]);
      if (!list1) {
        const w = h("div"), x = h("div"), y = h("div");
        say = sayIt({ onsaved: () => { toast("You’ll hear about it"); load(); }, instead: () => form(null) });
        fill(el, h("div.head", h("div", h("h1", "Alerts"), h("p", "Say what you want to hear about, in your own words. Alerts show up here and on Home, and can go to your phone through Home Assistant."))), say, w, x, y);
        ideas = part(w); list1 = part(x); list2 = part(y);
        const asked = new URLSearchParams(location.hash.split("?")[1]).get("say");
        if (asked) say.write(asked);
      }
      ideas(d.ideas, () => (d.ideas.length ? h("div.tries", h("span.small.dim", "For example"), d.ideas.map((t) => h("button.link", { type: "button", onclick: () => say.write(t) }, t))) : null));
      list1(d.watchers, () => (d.watchers.length ? h("section.sect", h("h2", "Your alerts"), h("ul.rules", d.watchers.map(row))) : null));
      list2([a.alerts, d.watchers.length], () => (d.watchers.length || a.alerts.length ? h("section.sect", h("h2", "What went off in the last 7 days"), a.alerts.length ? h("ul.went", a.alerts.map(off)) : h("p.dim", "Nothing.")) : null));
    } catch (e) { if (!list1) fill(el, problem(e, load)); }
  }
  const row = (w) => h("li", { class: w.enabled ? "" : "off" }, h("div.grow", h("h3", w.words || w.name), w.words ? null : h("p", sentence(w)),
    h("p.small.dim", !w.enabled ? "Off" : w.went ? `Went off ${times(w.went)} in the last 7 days, ${w.went > 1 ? "last " : ""}${w.last}` : "Hasn’t gone off in the last 7 days", w.webhook_url ? `. Also sent to ${w.webhook_url}` : "")),
    h("div.row", h("button.btn.small", { onclick: () => (w.kind === "told" ? change(w) : form(w)), "aria-label": `Edit: ${w.words || w.name}` }, "Edit"), toggle(w.words || w.name, w.enabled, (on) => save({ ...w, enabled: on }))));
  const off = (x) => { const s = whatWentOff(x); return h("li", h("a", { href: `#/day/${x.date}` }, h("span.at", cap(x.when)), h("span", h("b", s.what), s.how ? h("small", s.how) : null, NOTE[x.outcome] ? h("small", NOTE[x.outcome]) : null))); };
  const save = async (w) => { await putJson(`/api/watchers/${w.id}`, w); await load(); };
  const drop = (w, dlg) => async () => { if (await ask("Delete this alert?", "What it told you before stays in the list.", "Delete it")) { await run(null, () => del(`/api/watchers/${w.id}`), "Alert deleted"); dlg().close(); load(); } };
  const hookField = (hook, w) => h("details", { open: !!w?.webhook_url }, h("summary", "Send it somewhere too"), h("div.pad", field("Webhook on your home network", hook, "For example a Home Assistant webhook that notifies your phone.")));

  // An alert in your own words is changed in your own words.
  function change(w) {
    const hook = h("input", { value: w.webhook_url || "", placeholder: "http://192.168.1.20:8123/api/webhook/…", autocomplete: "off" });
    const line = sayIt({ value: w.params.sentence || w.words, id: w.id, hook: () => hook.value.trim(), button: "Save", onsaved: () => { dlg.close(); toast("Alert changed"); load(); } });
    const dlg = dialog("Edit alert", h("div.stack", line, hookField(hook, w), h("div.row", h("button.btn.danger", { type: "button", onclick: drop(w, () => dlg) }, "Delete"))));
  }
  function form(w) {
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
      h("fieldset", h("legend", "Only between"), h("div.row", start, h("span", "and"), end, h("span.small.dim", "Leave it empty for any time."))), field("Call it", name), hookField(hook, w), err,
      h("div.row.split", h("button.btn.main", w ? "Save" : "Add the alert"), w ? h("button.btn.danger", { type: "button", onclick: drop(w, () => dlg) }, "Delete") : null)));
    show();
  }
  load();
  return { el, refresh: (c) => { if (c.has("alerts")) load(); } };
}
