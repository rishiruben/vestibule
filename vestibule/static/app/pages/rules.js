import { h, api, post, putJson, del, fill, part, run, ask, dialog, toast, toggle, waiting, problem, choose, field, pick, cap, list, times, KIND, KINDS } from "../lib.js";
import { receipt } from "../receipts.js";

export const clock = (t) => { const [a, b] = t.split(":").map(Number); return `${a % 12 || 12}${b ? `:${String(b).padStart(2, "0")}` : ""} ${a < 12 ? "am" : "pm"}`; };
const quote = (xs) => list(xs.map((x) => `“${x}”`));
const SCOPE = [["share", "Agents aren’t told"], ["record", "Not recorded at all"]];

function say(r, cams) {
  const p = r.params, rec = r.scope === "record", rooms = (p.rooms || []).map((x) => x);
  switch (r.kind) {
    case "topic": return [r.label, r.help];
    case "words": return ["Words you’ve chosen", `Anything that mentions ${quote(p.words || [])}.`];
    case "rooms": return [rec ? "Rooms that aren’t recorded" : "Private rooms", `${cap(list(rooms))}. ${rec ? "The cameras there aren’t looked at." : "Nothing that happens there gets out."}`];
    case "cameras": return [rec ? "Cameras that aren’t recorded" : "Private cameras", `${list((p.cameras || []).map((id) => cams.find((c) => c.id === id)?.name || id))}.`];
    case "quiet_hours": return ["Quiet hours", `From ${clock(p.start)} to ${clock(p.end)}, ${rec ? "nothing is recorded." : "agents hear nothing about what happens."}`];
    case "empty_home": return ["Whether anyone is home", "No agent is told if the house is empty: no comings, no goings, no “nobody’s home”."];
    case "allowlist": { const where = [...(p.cameras || []).map((id) => (id === "*" ? "every room" : cams.find((c) => c.id === id)?.name || id)), ...rooms]; return ["Only what’s listed", `In ${where.length > 1 || where[0] !== "every room" ? "the " : ""}${list(where)}, ${rec ? "only" : "agents only get"} ${list((p.kinds || []).map((k) => KIND[k].toLowerCase()))}${p.subjects?.length ? `, and only ${list(p.subjects)}` : ""}${rec ? " is recorded" : ""}.`]; }
    default: return [r.label, ""];
  }
}

export default function rules() {
  const el = h("div.narrower", waiting());
  let d, draw, sure;
  async function load() {
    try {
      d = await api("/api/boundaries");
      if (!draw) {
        const a = h("div"), b = h("div");
        fill(el, h("div.head", h("div", h("h1", "House rules"), h("p", "They come before anything you share, for every agent. An agent is never told that a rule kept something from it.")), h("button.btn.main", { onclick: () => edit(null) }, "Add a rule")), a, b);
        draw = part(a); sure = part(b); sure(1, check);
        putJson("/api/settings", { rules_seen: true }).catch(() => {});
      }
      draw([d.rules, d.held_today, d.still_tell], () => [h("ul.rules", d.rules.map(row)), h("p.small.dim.keep", h("button.link", { onclick: reset }, "Go back to the recommended rules"))]);
    } catch (e) { if (!draw) fill(el, problem(e, load)); }
  }
  const save = async (r, change) => { await putJson(`/api/boundaries/${r.id}`, { kind: r.kind, scope: r.scope, enabled: r.enabled, params: r.params, ...change }); await load(); };
  const row = (r) => {
    const [title, text] = say(r, d.cameras), n = d.held_today[r.id];
    return h("li", { class: r.enabled ? "" : "off" }, h("div.grow", h("h3", title), h("p", text), r.enabled && r.guarantee === "best_effort" ? h("p.small.dimmer", "Goes by what your model notices, so it can miss something unusual.") : null,
      r.kind === "empty_home" && r.enabled && d.still_tell.length ? h("p.small", d.still_tell.map((a, i) => [i ? (i === d.still_tell.length - 1 ? " and " : ", ") : "", h("a", { href: `#/agents/${a.id}` }, a.name)]), " could still work it out from other things you share.") : null,
      n ? h("p.small", h("span.held.show", `Kept something back ${times(n)} today`)) : null),
      h("div.row", r.enabled && r.kind !== "empty_home" ? choose(SCOPE, r.scope, { "aria-label": `${title}: what happens`, class: "slim", onchange: (e) => save(r, { scope: e.target.value }).catch((x) => { toast(x.message, { bad: true }); load(); }) }) : null,
        r.kind !== "topic" && r.kind !== "empty_home" ? h("button.btn.small", { onclick: () => edit(r) }, "Edit") : null, toggle(title, r.enabled, (on) => save(r, { enabled: on }))));
  };
  async function reset() { if (await ask("Go back to the recommended rules?", "The rules you’ve added are deleted, and the original six are set the way they came.", "Reset the rules")) { await run(null, () => post("/api/boundaries/reset"), "The recommended rules are back"); load(); } }

  // Try the rules against a made-up agent you share everything with.
  function check() {
    const out = h("div");
    return h("section.sect", h("h2", "Test them"), h("p", "This asks your home the questions a nosy agent would, as if you’d shared everything with it. Whatever comes back in blue is what your rules let through."),
      h("button.btn", { onclick: (e) => run(e.currentTarget, async () => { const r = await post("/api/boundaries/probe", {}); fill(out, h("ul.receipts.tested", r.results.map((x) => receipt({ id: x.id, when: "", asked: x.label, ok: x.ok, told: x.told, refused: x.refused, held: x.held, times: 1, kept: true }, { named: false })))); }) }, "Ask the questions"), out);
  }

  function edit(r) {
    const topics = Object.entries(d.topics).filter(([k]) => !d.rules.some((x) => x.kind === "topic" && x.params.topic === k)), KINDS_ = [["rooms", "A room"], ["cameras", "A camera"], ["words", "Certain words"], ["quiet_hours", "Certain hours"], ["allowlist", "Everything except…"], ...(d.rules.some((x) => x.kind === "empty_home") ? [] : [["empty_home", "Whether anyone is home"]]), ...topics.map(([k, t]) => [`topic:${k}`, t.label])];
    let kind = r?.kind || "rooms", scope = r?.scope || "share", p = structuredClone(r?.params || {});
    const box = h("div.stack"), err = h("p.formerr", { role: "alert" });
    const ticks = (all, now, label = (x) => cap(x)) => all.map((x) => pick(label(x), { value: x, checked: now.includes(x) })), got = (sel) => [...box.querySelectorAll(`${sel} input:checked`)].map((i) => i.value);
    const show = () => fill(box, kind === "rooms" ? [h("fieldset.f-rooms", h("legend", "Which rooms?"), h("div.ticks", ticks([...new Set([...d.rooms, ...(p.rooms || [])])], p.rooms || []))), field("Another room", h("input", { class: "f-more", placeholder: "guest room" }))]
      : kind === "cameras" ? h("fieldset.f-cams", h("legend", "Which cameras?"), h("div.ticks", ticks(d.cameras.map((c) => c.id), p.cameras || [], (id) => d.cameras.find((c) => c.id === id).name)))
        : kind === "words" ? field("Which words?", h("input", { class: "f-words", value: (p.words || []).join(", "), placeholder: "birthday, present" }), "Separate them with commas. Everything that mentions one is covered.")
          : kind === "quiet_hours" ? h("div.two", field("From", h("input", { type: "time", class: "f-start", value: p.start || "22:00" })), field("To", h("input", { type: "time", class: "f-end", value: p.end || "07:00" })))
            : kind === "allowlist" ? [h("p.small.dim", "In these rooms, only what you tick is covered by nothing else. Everything you don’t tick is held back."), h("fieldset.f-rooms", h("legend", "In which rooms?"), h("div.ticks", ticks(d.rooms, p.rooms || []))), h("fieldset.f-kinds", h("legend", "What’s still fine?"), h("div.ticks", KINDS.map((k) => pick(KIND[k], { value: k, checked: (p.kinds || []).includes(k) })))), field("Only these things", h("input", { class: "f-subs", value: (p.subjects || []).join(", "), placeholder: "keys, wallet" }), "Leave it empty for any.")]
              : h("p.dim", kind === "empty_home" ? "No agent is told if the house is empty." : d.topics[kind.slice(6)].help),
      kind !== "empty_home" ? h("fieldset", h("legend", "Then"), SCOPE.map(([k, n]) => h("label.pick", h("input", { type: "radio", name: "scope", checked: scope === k, onchange: () => { scope = k; } }), h("span", n)))) : null);
    const split = (sel) => (box.querySelector(sel)?.value || "").split(",").map((x) => x.trim()).filter(Boolean);
    const submit = async (e) => {
      e.preventDefault(); err.textContent = "";
      const params = kind === "rooms" ? { rooms: [...new Set([...got(".f-rooms"), ...split(".f-more").map((x) => x.toLowerCase())])] } : kind === "cameras" ? { cameras: got(".f-cams") } : kind === "words" ? { words: split(".f-words") } : kind === "quiet_hours" ? { start: box.querySelector(".f-start").value, end: box.querySelector(".f-end").value }
        : kind === "allowlist" ? { rooms: got(".f-rooms"), ...(p.cameras?.length ? { cameras: p.cameras } : {}), kinds: got(".f-kinds"), ...(split(".f-subs").length ? { subjects: split(".f-subs") } : {}) } : kind.startsWith("topic:") ? { topic: kind.slice(6) } : {};
      const missing = { rooms: !params.rooms?.length && "Pick at least one room.", cameras: !params.cameras?.length && "Pick at least one camera.", words: !params.words?.length && "Type at least one word.", allowlist: (!params.rooms?.length && !params.cameras?.length && "Pick at least one room.") || (!params.kinds?.length && "Tick at least one kind of thing.") }[kind];
      if (missing) { err.textContent = missing; return; }
      const base = kind.split(":")[0], id = r?.id || (kind.startsWith("topic:") ? kind.slice(6) : base === "empty_home" ? "empty-home" : `${base.replace("_", "-")}-${Date.now().toString(36)}`);
      try { await putJson(`/api/boundaries/${id}`, { kind: base, scope, enabled: true, params }); dlg.close(); toast(r ? "Rule changed" : "Rule added"); load(); } catch (x) { err.textContent = x.message; }
    };
    const dlg = dialog(r ? say(r, d.cameras)[0] : "Add a rule", h("form.stack", { onsubmit: submit }, r ? null : field("What’s it about?", choose(KINDS_, kind, { onchange: (e) => { kind = e.target.value; p = {}; show(); } })), box, err,
      h("div.row.split", h("button.btn.main", r ? "Save" : "Add the rule"), r ? h("button.btn.danger", { type: "button", onclick: async () => { if (await ask("Delete this rule?", "Agents may then be told what it was holding back, if you’ve shared it with them.", "Delete it")) { await run(null, () => del(`/api/boundaries/${r.id}`), "Rule deleted"); dlg.close(); load(); } } }, "Delete") : null)));
    show();
  }
  load();
  return { el, refresh: (c) => { if (c.has("receipts")) load(); } };
}
