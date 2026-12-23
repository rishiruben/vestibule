import { h, inThe, inThese, api, post, putJson, del, fill, part, run, ask, toast, waiting, problem, plural, times, cap, list, field, KIND, KINDS, icon, $ } from "../lib.js";
import { requestCard, endExtra } from "../door.js";
import { receiptFeed } from "../receipts.js";
import { table, limits, spread, squeeze, smallPlan } from "../access.js";
import { askBox } from "../ask.js";
import { couldTell } from "../could.js";
import { refreshState } from "../main.js";
import { needed } from "../downloads.js";

export default function agents(ctx) {
  const [which] = ctx.args;
  return which === "new" ? add(ctx) : which ? one(ctx, which) : all(ctx);
}
const words = (a) => (a.detail === "aggregate" ? "Only whether someone is home" : a.rooms.length ? `${cap(list(KINDS.filter((k) => a.kinds.includes(k)).map((k) => KIND[k].toLowerCase()).slice(0, 4)))}${a.kinds.length > 4 ? ` and ${a.kinds.length - 4} more` : ""}, ${inThese(a.rooms)}` : "Nothing yet");
const today = (a) => (a.today.asked ? `Asked ${times(a.today.asked)} today${a.today.held ? `. Something was held back ${times(a.today.held)}` : ""}` : a.last_call ? `Last asked ${a.last_call}` : "Hasn’t asked anything yet");

// ---------------------------------------------------------------- all of them
function all() {
  const el = h("div.narrower", waiting());
  let parts;
  const feed = receiptFeed(null, { none: "Nothing has been asked yet. Every question an agent asks shows up here, with the exact answer it got." });
  async function load() {
    try {
      const [{ agents: xs }, d] = await Promise.all([list_(), api("/api/requests")]), on = xs.filter((a) => a.active), off = xs.filter((a) => !a.active);
      if (!parts) {
        const a = h("div"), b = h("div"), c = h("div");
        fill(el, h("div.head", h("div", h("h1", "Agents"), h("p", "Each one sees only what you’ve ticked, minus your house rules. Everything it asks is written down below.")), h("a.btn.main", { href: "#/agents/new" }, "Let an agent in")), a, b, h("section.sect", h("h2", "What they asked"), feed.el), c);
        parts = [part(a), part(b), part(c)];
      }
      parts[0]([d.waiting], () => (d.waiting.length ? h("div.asks", d.waiting.map((q) => requestCard(q, () => { load(); refreshState(); }))) : null));
      parts[1]([on.map((a) => ({ ...a, last: 0 }))], () => (on.length ? h("ul.agents", on.map((a) => h("li", h("a.bigname", { href: `#/agents/${a.id}` }, a.name), h("div.grow", h("p", words(a)), a.extras.map((x) => h("p.small", h("span.glass", `Also ${x.what} ${inThe(x.where)} until ${x.until_label.replace("today at ", "")}`), " ", h("button.link.small", { onclick: endExtra(x, load) }, "End now"))), ["yes", "partly"].includes(a.could_tell.state) ? h("p.small", h("a", { href: `#/agents/${a.id}` }, `Could ${a.could_tell.state === "yes" ? "mostly" : "sometimes"} work out when nobody’s home${a.could_tell.from.length ? `, from ${list(a.could_tell.from)}` : ""}`)) : null,
        h("p.small.dim", a.paused ? "Paused. It gets nothing until you resume it." : today(a), a.expires_label ? `. Ends ${a.expires_label}` : "")),
        h("button.btn.small", { onclick: (e) => run(e.currentTarget, () => post(`/api/agents/${a.id}/${a.paused ? "resume" : "pause"}`)).then(load) }, a.paused ? "Resume" : "Pause"))))
        : h("div.empty", h("h3", "Nobody has been let in"), h("p", "Hermes, Claude or any agent that speaks MCP can ask your home questions. It gets nothing until you add it here, and you choose room by room what it may know."), h("div.row", h("a.btn.main", { href: "#/agents/new" }, "Let an agent in")))));
      parts[2]([off, d.answered], () => [off.length ? h("details.sect", h("summary", `${plural(off.length, "agent")} no longer let in`), h("ul.agents", off.map((a) => h("li", h("span.bigname", a.name), h("div.grow", h("p.dim", a.revoked ? "You ended its access." : `Its access ended ${a.expires_label}.`)), h("button.btn.small.danger", { onclick: async (e) => { const b = e.currentTarget; if (await ask(`Delete everything about ${a.name}?`, "Its access is already over. This also deletes what it asked and what it was told.", "Delete")) { await run(b, () => del(`/api/agents/${a.id}`)); load(); } } }, "Delete"))))) : null]);
    } catch (e) { if (!parts) fill(el, problem(e, load)); }
  }
  load();
  return { el, refresh: (c) => { load(); if (c.has("receipts")) feed.refresh(); } };
}
const list_ = async () => { const { agents } = await api("/api/agents"); return { agents: await Promise.all(agents.map((a) => api(`/api/agents/${a.id}`))) }; };
const cameras = async () => { const [home, { cameras }] = await Promise.all([api("/api/home"), api("/api/agents")]); return { plan: home.plan, cams: cameras }; };

// ---------------------------------------------------------------- one of them
function one(ctx, id) {
  const el = h("div", waiting());
  let a, cams, plan, v, bar, live, top, sources, could;
  const feed = receiptFeed(id, { named: false, none: "It hasn’t asked anything yet. Its questions, and the exact answers it got, show up here." });
  const fresh = () => ({ rows: spread(a.access, cams), later: [...(a.access["*"] || [])], pictures: [...a.picture_cameras], detail: a.detail, history_hours: a.history_hours, ends: a.expires_label ? `Until ${a.expires_label}` : "", sources: { ...a.sources } });
  const changes = () => {
    const was = fresh(), out = {}, eq = (x, y) => JSON.stringify(x) === JSON.stringify(y), access = squeeze(v.rows, v.later, cams), norm = (o) => Object.fromEntries(Object.entries(o).map(([k, xs]) => [k, [...xs].sort()]).sort());
    if (!eq(norm(access), norm(squeeze(was.rows, was.later, cams)))) out.access = access;
    if (v.detail !== was.detail) out.detail = v.detail;
    if (v.history_hours !== was.history_hours) out.history_hours = v.history_hours == null ? "all" : v.history_hours;
    if (v.expires && v.expires !== "keep" && !(v.expires === "always" && !was.ends)) out.expires = v.expires;
    if (!eq([...v.pictures].sort(), [...was.pictures].sort())) out.pictures = v.pictures;
    if (!eq(v.sources, was.sources)) out.sources = v.sources;
    return out;
  };
  const changed = (redraw) => {
    if (redraw) el.querySelector(".access")?.redraw();
    const dirty = Object.keys(changes()).length > 0;
    bar.hidden = !dirty;
    drawMini(); blur(); could.update();
  };
  const untick = (kinds) => {
    for (const k of kinds) { if (k === "pictures") v.pictures.length = 0; for (const xs of [v.later, ...Object.values(v.rows)]) { const i = xs.indexOf(k); if (i >= 0) xs.splice(i, 1); } }
    changed(true);
    bar.scrollIntoView({ block: "nearest", behavior: "smooth" });
  };
  // Pictures only leave blurred, so they need the detector that finds people first.
  const blur = async () => {
    const box = el.querySelector(".blurbox");
    if (!box || !v.pictures.length) { if (box) fill(box); return; }
    if (box.children.length || blur.ok) return;
    const d = await api("/api/downloads").catch(() => null);
    if (d?.blur.ready && d.blur.possible) { blur.ok = true; return; }
    if (d && !box.children.length) fill(box, needed("blur", "One download before it gets pictures", "A small detector finds the people in a picture so they can be blurred. It runs on this computer. Until it’s here, no picture is shared.", () => { blur.ok = true; fill(box); }));
  };
  const drawMini = () => { const w = el.querySelector(".mini-box"); if (w?.clientWidth) fill(w, smallPlan(plan, cams, v, w.clientWidth), h("p.small.dim", v.detail === "aggregate" ? "It learns whether someone is home, and nothing about any room." : "The rooms it can look into.")); };
  const edit = () => {
    v = fresh();
    bar = h("div.savebar", { hidden: true, role: "region", "aria-label": "Unsaved changes" }, h("span", "Not saved yet"), h("div.row", h("button.btn.small", { onclick: draw }, "Undo"), h("button.btn.small.main", { onclick: (e) => run(e.currentTarget, async () => { a = await putJson(`/api/agents/${id}`, changes()); draw(); }, "Saved") }, "Save changes")));
    const on = Object.entries(sources.sources).filter(([, s]) => s.enabled);
    return h("section.sect", h("h2", "What it may see"), h("div.seewhat", h("div.mini-box"), limits(v, changed)), table(v, cams, changed), h("div.blurbox"), could = couldTell(() => ({ access: squeeze(v.rows, v.later, cams), detail: v.detail, pictures: v.pictures }), { stop: untick }),
      h("div.docs", h("h3", "Documents"), on.length ? h("ul", on.map(([k, s]) => h("li", h("span", s.label), h("div.lens.three", { role: "radiogroup", "aria-label": s.label }, [["block", "Nothing"], ["redact", "With details removed"], ["send", "As they are"]].map(([w, t]) => h("button", { type: "button", role: "radio", "aria-checked": String((v.sources[k] || "block") === w), onclick: (e) => { v.sources[k] = w; for (const b of e.currentTarget.parentElement.children) b.setAttribute("aria-checked", String(b === e.currentTarget)); changed(); } }, t))))))
        : h("p.dim", "Email, Google Drive and files are off. ", h("a", { href: "#/settings/documents" }, "Set them up"))), bar);
  };
  function draw() {
    const end = async (e) => { const b = e.currentTarget; if (await ask(`End ${a.name}’s access?`, "Its token stops working at once. To let it back in, you’d connect it again.", "End its access")) { await run(b, () => post(`/api/agents/${id}/revoke`), `${a.name} is out`); ctx.go("agents"); } };
    live = h("div"); top = part(live); drawTop();
    fill(el, h("a.back", { href: "#/agents" }, "All agents"), live, edit(),
      h("section.sect", h("h2", `Try it as ${a.name}`), h("p", "The answer goes through its real access and your house rules. Nothing is sent to it, and nothing is logged."), askBox(["Is anyone home?", "What happened today?", "Was there a baby today?", "Who is in the bedroom?"], a)),
      h("section.sect", h("h2", "What it asked"), feed.el),
      h("section.sect.ends", h("button.btn.danger", { onclick: end }, `End ${a.name}’s access`)));
    requestAnimationFrame(drawMini); blur(); could.update(0);
  }
  const drawTop = () => top([a.name, a.paused, a.extras, a.today, a.last_call, a.active], () => [h("div.head", h("div", h("h1", a.name), h("p", a.paused ? "Paused. It gets nothing until you resume it." : a.active ? `${today(a)}.` : "Its access has ended.")), a.active ? h("div.row", h("button.btn", { onclick: rename }, "Rename"), h("button.btn", { class: a.paused ? "main" : "", onclick: (e) => run(e.currentTarget, () => post(`/api/agents/${id}/${a.paused ? "resume" : "pause"}`)).then(load) }, a.paused ? "Resume" : "Pause")) : null),
    a.extras.length ? h("ul.lines", a.extras.map((x) => h("li", h("span", h("span.glass", `Also ${x.what} ${inThe(x.where)}, until ${x.until_label.replace("today at ", "")}`)), h("button.link", { onclick: endExtra(x, load) }, "End now")))) : null]);
  async function rename() {
    const { dialog } = await import("../lib.js"), input = h("input", { value: a.name, maxlength: 60, autocomplete: "off" });
    const d = dialog("Rename", h("form.row", { onsubmit: async (e) => { e.preventDefault(); if (await run(e.submitter, () => putJson(`/api/agents/${id}`, { name: input.value }))) { d.close(); load(); refreshState(); } } }, h("div.grow", input), h("button.btn.main", "Save")));
    input.setAttribute("aria-label", "Name"); input.select();
  }
  async function load() {
    try {
      const first = !a;
      a = await api(`/api/agents/${encodeURIComponent(id)}`);
      if (first) { [{ plan, cams }, sources] = await Promise.all([cameras(), api("/api/sources")]); draw(); new ResizeObserver(() => requestAnimationFrame(drawMini)).observe(el); } else drawTop();
    } catch (e) { if (!a || !cams) fill(el, h("a.back", { href: "#/agents" }, "All agents"), problem(e, load)); }
  }
  load();
  return { el, refresh: (c) => { load(); if (c.has("receipts")) feed.refresh(); } };
}

// ---------------------------------------------------------------- let one in
const WHO = [["hermes", "Hermes", "One command to paste on its server. No token to copy."], ["claude", "Claude Code", "One command to paste in a terminal."], ["other", "Another agent", "Anything that speaks MCP over HTTP."]];
const START = [["people", "Most things", "Who’s there, what people do, pets and things in every room that isn’t private.", { detail: "full", kinds: ["presence", "activities", "pets", "objects", "audio", "plants"] }],
  ["things", "Pets and things, not people", "Where the keys are and what the dog is up to. It isn’t told who’s home.", { detail: "summary", kinds: ["pets", "objects", "plants"] }],
  ["yes", "Only whether someone is home", "A yes or no, nothing else.", { detail: "aggregate", kinds: ["presence"] }]];

function add(ctx) {
  const el = h("div.narrow", waiting());
  let cams, plan, v, who = "hermes", start = "people", name, made;
  const could = couldTell(() => ({ access: squeeze(v.rows, v.later, cams), detail: v.detail, pictures: v.pictures }), { folded: true });
  const reset = (s) => { const p = START.find(([k]) => k === s)[3]; v = { rows: Object.fromEntries(cams.map((c) => [c.id, [...p.kinds]])), later: [...p.kinds], pictures: [], detail: p.detail, history_hours: 24, ends: "" }; };
  const cards = (legend, xs, now, set) => h("fieldset.cards", h("legend", legend), xs.map(([k, n, t]) => h("label.card", h("input", { type: "radio", name: legend, checked: k === now(), onchange: () => set(k) }), h("span", h("b", n), h("small", t)))));
  const draw = () => {
    name = h("input", { value: "Hermes", maxlength: 60, autocomplete: "off" });
    const custom = h("details.custom", h("summary", "Choose room by room"), h("div"));
    const fine = () => { const box = custom.lastChild; fill(box, h("div.mini-box"), limits(v, (r) => { if (r) box.querySelector(".access").redraw(); mini(); }), table(v, cams, mini)); mini(); };
    const mini = () => { could.update(); const w = custom.querySelector(".mini-box"); if (w?.clientWidth) fill(w, smallPlan(plan, cams, v, w.clientWidth)); };
    custom.addEventListener("toggle", () => { if (custom.open) fine(); });
    fill(el, h("a.back", { href: "#/agents" }, "All agents"), h("div.head", h("div", h("h1", "Let an agent in"), h("p", "It can ask your home questions, and gets only what you choose here. Your house rules apply to every agent."))),
      h("form.stack", { onsubmit: connect }, cards("Who is it?", WHO, () => who, (k) => { who = k; name.value = WHO.find((x) => x[0] === k)[1].replace("Another agent", ""); if (!name.value) name.focus(); }), field("What do you call it?", name),
        cards("What may it see?", START, () => start, (k) => { start = k; reset(k); could.update(0); if (custom.open) fine(); }), custom, could, h("div.row", h("button.btn.main", "Connect it"))));
    could.update(0);
  };
  async function connect(e) {
    e.preventDefault();
    const body = { name: name.value.trim() || WHO.find((x) => x[0] === who)[1], access: squeeze(v.rows, v.later, cams), detail: v.detail, history_hours: v.history_hours ?? "all" };
    made = await run(e.submitter, async () => {
      const r = await post(who === "hermes" ? "/api/agents/connect-hermes" : "/api/agents", body);
      const more = { ...(v.pictures.length ? { pictures: v.pictures } : {}), ...(v.expires && v.expires !== "always" ? { expires: v.expires } : {}) };
      if (Object.keys(more).length) await putJson(`/api/agents/${r.id}`, more);
      return { ...r, name: body.name };
    });
    if (made) { refreshState(); await show(); }
  }
  const copyable = (text, label) => h("div.copy", h("pre", { tabindex: 0 }, text), h("button.btn.small", { onclick: async (e) => { const b = e.currentTarget; try { await navigator.clipboard.writeText(text); b.textContent = "Copied"; } catch { getSelection().selectAllChildren(b.previousSibling); b.textContent = "Press Ctrl C"; } setTimeout(() => { b.textContent = label || "Copy"; }, 1800); } }, label || "Copy"));
  async function show() {
    const srv = await api("/api/agent-server").catch(() => ({ up: true, network: true, taken: false }));
    fill(el, h("div.head", h("div", h("h1", `Connect ${made.name}`), h("p", who === "hermes" ? "Paste this on the computer Hermes runs on. The code works once, for ten minutes." : "This holds its key, and it’s shown only now. Anyone who has it sees what this agent may see."))),
      srv.taken ? h("p.callout", `Another program on this computer uses port ${srv.port}. Restart Vestibule and it picks a free one, then connect again.`)
        : !srv.up ? h("p.callout", "The part agents talk to isn’t running. Start Vestibule with ", h("code", who === "hermes" ? "vestibule start --lan" : "vestibule start"), " and this will work.")
          : !srv.network && who === "hermes" ? h("p.callout", "This works if Hermes runs on this computer. For one on another computer, start Vestibule with ", h("code", "vestibule start --lan"), ".") : null,
      who === "hermes" ? copyable(made.server_command) : who === "claude" ? copyable(made.claude_code) : h("div.stack", field("Address", h("input", { readonly: true, value: made.mcp_url })), field("Token", h("input", { readonly: true, value: made.token })), h("details", h("summary", "As a config file"), copyable(JSON.stringify(made.config, null, 2)))),
      h("div.wait-for", { "aria-live": "polite" }, status(null)), h("div.row", h("a.btn", { href: `#/agents/${made.id}` }, "Change what it may see"), h("a.btn", { href: "#/agents" }, "Done")));
    check();
  }
  const status = (last) => (last ? [h("span.tick", icon.check()), h("p", h("b", `${made.name} is connected.`), " It just said hello.")] : [h("span.spin"), h("p.dim", `Waiting for ${made.name} to say hello…`)]);
  const check = async () => { if (!made) return; const a = await api(`/api/agents/${made.id}`).catch(() => null), box = $(".wait-for", el); if (a?.last && box && !box.dataset.done) { box.dataset.done = "1"; fill(box, status(a.last)); } };
  cameras().then((x) => { ({ cams, plan } = x); reset("people"); draw(); }, (e) => fill(el, problem(e, ctx.again)));
  return { el, refresh: (c) => { if (c.has("receipts")) check(); } };
}
export { toast };
