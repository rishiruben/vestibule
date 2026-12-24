// The day on the floor plan: your home as it was at one minute, or played from change to change. It's drawn
// from the record, not filmed, so it can only show what is written down.
import { h, svg, list, plural, inThe, part, icon } from "./lib.js";
import { drawPlan } from "./plan.js";
import { homeAt, askedAt, changesOf, clock } from "./then.js";

const nice = (t) => t.replace(/\btv\b/g, "TV").replace(/^lying$/, "lying down");
const mark = (d) => svg("svg", { width: 14, height: 14, viewBox: "0 0 14 14", "aria-hidden": "true" }, svg("path", { d, fill: "currentColor" }));
export const PLAY = "M2.5 1v12L13 7z", PAUSE = "M2 1h3.6v12H2zM8.4 1H12v12H8.4z", BACK = "M9.5 1.5v11L3 7z", ON = "M4.5 1.5v11L11 7z";

// `host` gets the plan. `strips` is around the day's strips: its --at moves the line that says when.
export function replay(host, strips, { onroom, onmove }) {
  let d, as, m = null, turn = 0, before = {}, width = 0;
  const view = h("div.then-plan"), when = h("h2.clock"), said = h("ul.then-said"), draw = part(view), tell = part(said);
  const slide = h("input.scrub", { type: "range", min: 0, step: 5, "aria-label": "Time of day", oninput: (e) => { stop(); go(Number(e.target.value)); } });
  const playing = h("button.btn", { onclick: () => (turn ? stop() : play()) });
  const el = h("section.then", { "aria-label": "Your home at one moment" }, view, h("div.then-side", h("div.row.split", when, h("button.x", { "aria-label": "Close the plan", onclick: close }, icon.x())), said, slide,
    h("div.row", h("button.btn", { "aria-label": "The change before", title: "The change before", onclick: () => jump(-1) }, mark(BACK)), playing, h("button.btn", { "aria-label": "The next change", title: "The next change", onclick: () => jump(1) }, mark(ON)))));
  const label = () => { playing.replaceChildren(mark(turn ? PAUSE : PLAY), turn ? "Pause" : m >= d.upto ? "Play again" : "Play"); };
  new ResizeObserver(() => requestAnimationFrame(() => { if (m !== null && view.clientWidth && view.clientWidth !== width) paint(); })).observe(view);

  function paint() {
    width = view.clientWidth;
    const real = homeAt(d, m), asked = askedAt(d, m), rooms = (as ? through(real, homeAt(d, m, d.agent_lanes || [])) : real).map((r) => ({ ...r, then: true, online: true, items: [], cameras: [], seen_by: [] }));
    const now = Object.fromEntries(real.map((r) => [r.room, JSON.stringify([r.people, r.doing, r.pets, r.news])]));
    if (width) draw([width, rooms, asked, d.plan, as?.id], () => {
      const plan = drawPlan({ plan: d.plan, rooms, as, wanted: new Set(), door: { open: asked.some((x) => x.ok) }, agents: asked.map((x) => ({ id: x.agent, name: x.name })), requests: asked.map((x) => ({ agent: x.agent })) }, width, { onroom });
      for (const b of plan.querySelectorAll(".room")) { const r = b.dataset.key.slice(5); if (before[r] !== undefined && before[r] !== now[r]) b.classList.add("turned"); }
      return plan;
    });
    before = now;
    const time = clock(d, m), rows = lines(rooms, asked);
    when.textContent = time;
    tell([rows, as?.name], () => (rows.length ? rows.map((x) => h("li", { class: x.kind || "" }, as && !x.kind ? h(x.sees ? "span.glass" : "span.held", { tabindex: x.sees ? undefined : 0, "aria-label": x.sees ? undefined : `Hidden from ${as.name}: ${x.text}` }, x.text) : x.text)) : h("li.dim", "Nothing recorded at this moment.")));
    slide.max = Math.floor(d.upto); slide.value = m;
    slide.setAttribute("aria-valuetext", [time, ...rows.map((x) => x.text)].join(". "));
    slide.style.setProperty("--done", `${(m / Math.max(1, d.upto)) * 100}%`);
    line(m); label(); onmove(m);
  }
  function line(at) {
    strips.style.setProperty("--at", at / d.length);
    const c = strips.querySelector(".cursor"), box = strips.querySelector(".scroller");
    if (!c) return;
    c.firstChild.textContent = clock(d, at);
    if (m !== null && box && box.scrollWidth > box.clientWidth) { const x = c.offsetLeft; if (x < box.scrollLeft + 120 || x > box.scrollLeft + box.clientWidth - 60) box.scrollTo({ left: x - box.clientWidth / 2, behavior: "smooth" }); }
  }
  const lines = (rooms, asked) => [
    ...rooms.filter((r) => r.people).map((r) => ({ text: `${plural(r.people, "person", "people")} ${inThe(r.room)}${r.doing.length ? `, ${nice(list(r.doing))}` : ""}`, sees: r.facts?.filter((f) => f.part !== "pet" && f.part !== "news").every((f) => f.sees) })),
    ...rooms.flatMap((r) => r.pets.map((p) => ({ text: `${(!as && d.pets[p.pet]) || `The ${p.pet}`} ${inThe(r.room)}${p.doing ? `, ${nice(p.doing)}` : ""}`, sees: r.facts?.find((f) => f.part === "pet" && f.text === p.pet)?.sees }))),
    ...rooms.flatMap((r) => r.news.map((t) => ({ text: t, sees: r.facts?.find((f) => f.part === "news" && f.text === t)?.sees }))),
    ...asked.map((x) => ({ text: `${x.name} asked: “${x.asked}”${x.ok ? "" : " It got nothing."}`, kind: "guest" }))];

  function go(to) {
    const first = m === null;
    m = Math.max(0, Math.min(d.upto, to));
    if (first) { host.append(el); strips.classList.add("timed"); before = {}; }
    paint();
  }
  function jump(way) {
    stop();
    const all = changesOf(d), next = way > 0 ? all.find((x) => x > m + .01) : all.findLast((x) => x < m - .01);
    if (next !== undefined) go(next);
  }
  // From change to change, a little longer after a quiet stretch, so that two minutes at the door are seen too.
  function play() {
    const mine = ++turn, all = changesOf(d);
    if (m === null || m >= d.upto) go(0);
    strips.classList.add("moving"); label();
    const step = () => {
      if (mine !== turn || !el.isConnected) return;
      const next = all.find((x) => x > m + .01);
      if (next === undefined) { stop(); return; }
      const gap = next - m;
      go(next);
      setTimeout(step, 650 + Math.min(750, gap * 6));
    };
    setTimeout(step, 700);
  }
  function stop() { if (turn) { turn = 0; strips.classList.remove("moving"); label(); } }
  function close() { stop(); m = null; el.remove(); strips.classList.remove("timed"); onmove(null); }

  return {
    el, go: (to) => { stop(); go(to); }, play, stop, close, line,
    get open() { return m !== null; }, get minute() { return m; },
    load(day, agent) { const live = d && m !== null && m >= d.upto && day.today && day.date === d.date && !turn; d = day; as = agent; if (m !== null) { if (live) m = d.upto; paint(); } },
  };
}

// The same minute as one agent could tell it: what it has of each room, and what it hasn't.
function through(real, theirs) {
  const has = new Map(theirs.map((r) => [r.room, r])), why = "Not told";
  return real.map((r) => {
    const t = has.get(r.room);
    return { ...r, sees: Boolean(t), why: "Not shared", facts: [
      ...(r.people ? [{ part: "people", text: plural(r.people, "person", "people"), sees: t?.people === r.people, why }] : []),
      ...r.doing.map((x) => ({ part: "activity", text: x, sees: Boolean(t?.doing.includes(x)), why })),
      ...r.pets.map((p) => ({ part: "pet", text: p.pet, sees: Boolean(t?.pets.some((q) => q.pet === p.pet)), why })),
      ...r.news.map((x) => ({ part: "news", text: x, sees: Boolean(t?.news.includes(x)), why }))] };
  });
}
