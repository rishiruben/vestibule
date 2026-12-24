// The model at home: which ones are here, which one looks, and getting one. Nothing is fetched until you press a button.
import { h, api, post, fill, icon, run, toast } from "./lib.js";

const size = (m) => (m.gb ? `${m.gb} GB` : "");

// `brief` is for a new home: the one we'd take, and what's here already. `onready` runs once a model that is here looks.
export function modelList({ brief = false, onready = () => {} } = {}) {
  const el = h("div.models", { "aria-live": "polite" });
  let timer, all = false, waiting = "";       // `waiting`: the one that will look once it has come
  const act = (what, name) => (e) => run(e.currentTarget, () => post(`/api/models/${what}`, { name })).then((d) => { if (!d) return; draw(d); if (what === "choose") { toast(`${name} looks from now on.`); onready(d); } });
  const load = () => api("/api/models").then(draw, () => again(4000));
  const again = (ms) => { clearTimeout(timer); timer = setTimeout(() => el.isConnected && load(), ms); };

  const row = (d, m) => {
    const chosen = m.id === d.chosen, best = m.id === d.best;
    const about = m.state === "coming" ? h("div.coming", h("span.meter.wide", h("i", { style: { width: `${m.percent}%` } })), h("span.small.dim", `${m.percent}% of ${size(m)}. It looks as soon as it’s here. You can leave this page.`))
      : [h("p", [m.words, best && !m.here && !brief ? "Our pick." : ""].filter(Boolean).join(" ")), m.state === "failed" ? h("p.bad.small", m.error) : null];
    const action = m.here ? (chosen ? h("span.looks", icon.check(), "Looks for you") : h("button.btn.small", { onclick: act("choose", m.id) }, "Use this one"))
      : m.state === "coming" ? h("button.btn.small", { onclick: act("stop", m.id) }, "Stop")
      : d.can_download ? h("button.btn.small", { class: brief && best ? "main" : "", onclick: act("get", m.id) }, m.state === "failed" ? "Try again" : `Download, ${size(m)}`) : null;
    return h("li", { class: chosen && m.here ? "chosen" : "" }, h("div.grow", h("h3", m.id), about), h("div.row", action));
  };

  function draw(d) {
    clearTimeout(timer);
    const chosen = d.models.find((m) => m.id === d.chosen), coming = d.models.some((m) => m.state === "coming");
    if (waiting && !coming) { if (chosen?.id === waiting) { toast(`${waiting} is here. It looks from now on.`); onready(d); } waiting = ""; }
    if (coming) waiting = d.next;
    const main = d.models.filter((m) => m.here || m.state || (brief ? m.id === d.best : m.words)), rest = brief ? [] : d.models.filter((m) => !main.includes(m));
    fill(el, d.models.length ? h("ul.rules", [...main, ...(all ? rest : [])].map((m) => row(d, m))) : null,
      d.hoards && !brief ? h("div.callout", h("p", "Lemonade keeps old requests in memory, up to 8 GB of them. Vestibule never asks the same thing twice, so for your pictures that’s wasted. Here only Lemonade’s administrator can turn it off. In Lemonade’s own settings, add this to the llama.cpp arguments:"), h("p", h("code", "--cache-ram 0"))) : null,
      rest.length && !all ? h("button.btn.small", { onclick: () => { all = true; draw(d); } }, `Show ${rest.length} more that can see`) : null);
    if (coming) again(1500);
  }
  load();
  return el;
}
