import { h, api, post, fill, part, inThe, run, toast, waiting, problem, times, plural, list, cap, icon, $ } from "../lib.js";
import { drawPlan } from "../plan.js";
import { momentList } from "../moments.js";
import { requestCard } from "../door.js";
import { askBox } from "../ask.js";
import { looked } from "../looked.js";
import { lens, lensPicker, setDoor, state } from "../main.js";
import { roomSheet } from "../room.js";

export default function home(ctx) {
  const el = h("div.home", h("div.wait.first", h("i"), h("i"), h("i.tall"))), at = {};
  let data, width = 0, midnight = false;
  const frame = () => {
    for (const k of ["top", "asks", "plan", "today", "door", "missed", "guests"]) at[k] = part((at[`${k}El`] = h(`div.h-${k}`)));
    fill(el, at.topEl, at.asksEl, h("div.h-left", at.planEl, at.todayEl), h("div.h-right", at.doorEl, at.missedEl, at.guestsEl));
    new ResizeObserver(() => requestAnimationFrame(() => { if (at.planEl.clientWidth !== width && data) drawPlanPart(); })).observe(at.planEl);
  };
  const drawPlanPart = () => {
    width = at.planEl.clientWidth;
    if (!width || !data.rooms.length) return;
    const d = data;
    at.plan([width, d.rooms.map((r) => ({ ...r, updated: 0, cameras: r.cameras.map((c) => [c.name, c.online, r.online || c.last_seen]) })), d.plan, d.agents.map((a) => [a.id, a.name, a.paused]), d.requests.map((q) => q.agent), d.door.open, d.as, d.wanted],
      () => [drawPlan({ ...d, wanted: new Set(d.wanted) }, width, { phone: width < 470 || (width < 560 && innerWidth <= 980), onroom: (r) => roomSheet(r, d, load), ondoor: () => setDoor(!d.door.open).then(load, (e) => e.message && toast(e.message, { bad: true })) }), key(d)]);
  };
  async function load() {
    try {
      const d = await api(`/api/home${lens.query() || (looked.since && !midnight ? `?since=${looked.since}` : "")}`);
      if (!at.top) frame();
      const before = data && new Set(data.moments.map((m) => m.events[0]));
      data = d;
      el.classList.toggle("new", !d.rooms.length);
      if (!d.rooms.length) { const { setup } = await import("../setup.js"); fill(el, setup(d, load)); delete at.top; return; }
      at.top([d.headline, d.as, d.attention, state.agents], () => top(d, load));
      at.asks([d.as, d.asks, d.as ? d.tries : 0], () => [askBox(d.tries, d.as), d.as ? null : d.asks.map((q) => questionCard(q, load))]);
      drawPlanPart();
      at.door([d.requests, d.door], () => door(d, load));
      at.guests([d.requests.map((q) => q.agent), d.agents.map((a) => [a.id, a.name, a.paused, a.today, a.extras])], () => guests(d));
      at.missed([d.missed, midnight], () => missed(d, load, () => { midnight = !midnight; load(); }, midnight));
      if (at.today([d.moments, d.as, d.pets], () => today(d, load)) && before) for (const m of d.moments) if (!before.has(m.events[0])) $(`[data-id="m-${m.events[0]}"]`, at.todayEl)?.classList.add("fresh");
    } catch (e) { if (!data) fill(el, problem(e, load)); }
  }
  load();
  return { el, refresh: load };
}

function top(d, load) {
  const closed = d.rooms.filter((r) => !r.sees).map((r) => r.room), a = d.as;
  const about = !a ? d.headline.rest
    : !d.door.open ? "The door is closed, so no agent gets anything."
      : a.detail === "aggregate" ? `${d.headline.rest} ${a.name} only learns whether someone is home. No rooms, no times, no pictures.`
        : `${d.headline.rest} ${closed.length ? `The ${list(closed)} ${closed.length === 1 ? "is" : "are"} closed to ${a.name}.` : ""}`;
  return [h("div.head", h("div", h("h1", a ? h("span.glass", d.headline.head) : d.headline.head), about.trim() ? h("p", about.trim()) : null), lensPicker(a?.id || "", load)),
    !a && d.attention.length ? h("ul.lines", d.attention.slice(0, 4).map((x) => h("li", h("span", x.text), h("a", { href: `#/${x.go}` }, { model: "Local model", ha: "Home Assistant", privacy: "See why" }[x.id] || (x.go === "plants" ? "Plants" : "Cameras"))))) : null];
}

const key = (d) => {
  const seen = d.rooms.filter((r) => (d.as ? r.sees : r.seen_by.length)).length;
  return h("p.key", d.as ? [h("i.k-pane"), `${d.as.name} can look in`, h("i.k-shut"), "Closed to it"] : [seen ? [h("i.k-pane"), "An agent can look in"] : "No agent can look into any room", h("a.link", { href: "#/settings/plan" }, "Rearrange the rooms")]);
};

// Beside the plan's own front door: who's asking for something, or that it's closed.
function door(d, load) {
  if (d.door.open && !d.requests.length) return null;
  return [h("h2", d.door.open ? "At the door" : "The door is closed"),
    !d.door.open && h("p.dim", `No agent gets anything${d.door.until_label ? ` until ${d.door.until_label.replace("today at ", "")}` : ""}.`),
    d.requests.map((q) => requestCard(q, load))];
}

function guests(d) {
  const asking = new Set(d.requests.map((q) => q.agent));
  return [h("h2", "Your agents"),
    d.agents.length ? h("ul.guests", d.agents.map((a) => h("li", h("a", { href: `#/agents/${a.id}` }, a.name), h("span.dim", a.paused ? "Paused" : asking.has(a.id) && !a.today.asked ? "Waiting" : a.today.asked ? `Asked ${times(a.today.asked)} today` : "Quiet today"),
      a.extras.map((x) => h("small.dim", `Also ${x.what} ${inThe(x.where)}, until ${x.until_label.replace("today at ", "")}`))))) : h("p.dim", "Nobody has been let in. An agent sees nothing until you add it here."),
    h("a.btn.small", { href: "#/agents/new" }, "Add an agent")];
}

// The few things that mattered since you last looked. The log is further down, and on the Day page.
function missed(d, load, turn, midnight) {
  const m = d.missed;
  if (!m || (!m.lines.length && !m.since)) return null;
  const other = looked.since && h("button.link.small", { onclick: turn, "data-key": "since" }, midnight ? "Since you last looked" : "Since midnight");
  if (!m.lines.length) return h("div.row.split.nothing", h("p.dim", `Nothing to catch up on since you looked ${m.label}.`), other);
  return [h("div.row.split", h("h2", m.since ? `Since you looked ${m.label}` : "Today so far"), other),
    momentList(m.lines.map((x) => ({ ...x, type: "event", time: x.time.replace(/ (?=[ap]m$)/, "\u00a0") })), { id: "w", rooms: false, onchange: load })];
}

function today(d, load) {
  const a = d.as, few = a ? d.moments : d.moments.slice(0, 6);
  return [h("div.row.split", h("h2", a ? `What ${a.name} could tell you about today` : "Lately"), h("a.small", { href: "#/day" }, "The whole day")),
    few.length ? momentList(few, { as: a, pets: a ? {} : d.pets, q: lens.query("&"), onchange: load }) : h("p.dim", "Nothing has happened yet today.")];
}

function questionCard(q, load) {
  const send = (answer) => async (e) => { e.preventDefault?.(); const r = await run(e.submitter || e.currentTarget, () => post(`/api/questions/${q.id}/answer`, { answer })); if (r) { toast(answer ? "Thanks, it’s written down" : "Nothing recorded"); load(); } };
  const input = h("input", { "aria-label": "Something else", placeholder: "Something else", maxlength: 60, autocomplete: "off" });
  return h("section.what", h("img", { src: `/api/questions/${q.id}/image`, alt: "The close-up in question" }), h("div", h("h3", q.kind === "exercise" ? "Which exercise was this?" : q.kind === "taken_out" ? "What was taken out?" : q.kind === "put_away" ? "What was put away?" : "What is this?"),
    h("p.small.dim", `${cap(q.when)}${q.place ? `, ${q.place}` : ""}. The model wasn’t sure, so nothing is written down until you say.`),
    h("form.row", { onsubmit: (e) => send(input.value.trim() || null)(e) }, (q.candidates || []).slice(0, 3).map((c) => h("button.btn.small", { type: "button", onclick: send(c.name) }, cap(c.name))), h("div.other", input), h("button.btn.small", { type: "button", onclick: send(null) }, "Nothing"))));
}
export { icon, plural };
