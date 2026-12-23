// Receipts: what an agent asked, exactly what it was told, and what the house kept back.
import { h, api, fill, plural, icon, toast, $ } from "./lib.js";

const short = (w) => w.replace(/^today at /, "").replace(/^yesterday at /, "Yesterday, ");
export function receipt(r, { named = true } = {}) {
  const n = r.held.reduce((t, g) => t + g.items.length, 0), lines = r.told.length > 5 ? r.told.slice(0, 4) : r.told, rest = r.told.slice(lines.length);
  const more = rest.length ? h("button.link.small", { onclick: (e) => e.currentTarget.replaceWith(...rest.map((t) => h("p", h("span.glass", t)))) }, `and ${rest.length} more lines`) : null;
  return h("li.receipt", { "data-id": `r-${r.id}` }, h("div.when", h("time", short(r.when)), named && h("a", { href: `#/agents/${r.agent}` }, r.name), r.times > 1 && h("small", `${r.times} times since ${short(r.since)}`)),
    h("div.talk", h("p.q", r.asked),
      r.ok ? h("div.a", lines.map((t) => h("p", h("span.glass", t))), more, !r.kept && h("p.small.dim", "The words of this reply have been deleted.")) : h("p.no", h("span.held.show", "Nothing"), h("small.dim", ` ${r.refused}.`)),
      n ? h("details.heldback", h("summary", `${plural(n, "thing")} held back`), h("ul", r.held.flatMap((g) => g.items.map((i) => h("li", h("span.held", { tabindex: 0 }, [i.text, i.room, i.when].filter(Boolean).join(", ")), h("small.dim", ` ${g.label}`)))))) : null,
      r.note && r.ok ? h("p.small.dim", r.note) : null));
}

export function receiptFeed(agent, { named = true, none } = {}) {
  const el = h("div"), ol = h("ol.receipts");
  let next = null;
  const more = h("button.btn.small", { onclick: () => load(next) }, "Earlier");
  async function load(before) {
    try {
      const d = await api(`/api/receipts?limit=30${agent ? `&agent=${encodeURIComponent(agent)}` : ""}${before ? `&before=${before}` : ""}`), open = new Set([...ol.querySelectorAll("details[open]")].map((x) => x.closest("li").dataset.id));
      const items = d.receipts.map((r) => receipt(r, { named }));
      if (before) ol.append(...items); else ol.replaceChildren(...items);
      for (const id of open) { const x = $(`[data-id="${id}"] details`, ol); if (x) x.open = true; }
      next = d.more;
      if (!ol.children.length) fill(el, h("p.dim", none || "It hasn’t asked anything yet.")); else if (!before || !next) fill(el, ol, next ? more : null, h("p.small.dim.keep", `Replies are kept for ${plural(d.keep_days, "day")}. `, h("a", { href: "#/settings/privacy" }, "Change")));
    } catch (e) { if (!ol.children.length) fill(el, h("p.bad", e.message)); else toast(e.message, { bad: true }); }
  }
  load();
  return { el, refresh: () => { if (ol.children.length <= 30) load(); } };
}
export { icon };
