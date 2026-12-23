// Something Vestibule needs once from the internet. Nothing is fetched until you press the button.
import { h, api, post, fill } from "./lib.js";

export function needed(what, title, text, done) {
  const el = h("div.empty.needed");
  let timer;
  const draw = (d) => {
    clearTimeout(timer);
    if (d.ready) { done(); return; }
    if (what === "blur" && !d.possible) { fill(el, h("h3", title), h("p", "Blurring needs OpenCV, which isn’t installed. Run ", h("code", "pip install 'vestibule[redact]'"), " and start Vestibule again.")); return; }
    const pct = Math.min(100, (d.done_mb / d.mb) * 100);
    fill(el, h("h3", title), h("p", text), d.busy ? h("div.row.pad", h("span.meter.wide", h("i", { style: { width: `${pct}%` } })), h("span.small.dim", `${Math.round(d.done_mb)} of about ${d.mb} MB`))
      : [d.error ? h("p.bad.small", `${d.error[0].toUpperCase()}${d.error.slice(1)}`) : null, h("div.row", h("button.btn.main", { onclick: () => post(`/api/downloads/${what}`).then((x) => draw(x[what]), (e) => draw({ ...d, error: e.message })) }, d.error ? "Try again" : `Download it (${d.mb} MB)`))]);
    if (d.busy) timer = setTimeout(() => { if (el.isConnected) check(); }, 700);
  };
  const check = () => api("/api/downloads").then((x) => draw(x[what]), () => { timer = setTimeout(check, 2000); });
  check();
  return el;
}
