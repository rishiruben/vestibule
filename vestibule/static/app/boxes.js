// Draw boxes on a camera's picture: where a plant stands, or what must always be blacked out.
import { h, api, fill, waiting, $ } from "./lib.js";

export function boxes(cameraId, now, { most = 1, onchange, solid = false } = {}) {
  let xs = now.map((b) => [...b]), drag = null, pic;
  const layer = h("div.boxes"), el = h("div.boxer", waiting("tall"));
  const draw = () => fill(layer, xs.map((b, i) => h("div.box", { class: solid ? "solid" : "", style: { left: `${b[0] * 100}%`, top: `${b[1] * 100}%`, width: `${(b[2] - b[0]) * 100}%`, height: `${(b[3] - b[1]) * 100}%` } }, h("button", { type: "button", "aria-label": "Remove this box", onclick: () => { xs.splice(i, 1); draw(); onchange?.(xs); } }, "×"))));
  const at = (e) => { const r = layer.getBoundingClientRect(); return [Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)), Math.min(1, Math.max(0, (e.clientY - r.top) / r.height))]; };
  layer.addEventListener("pointerdown", (e) => { if (e.target !== layer) return; e.preventDefault(); layer.setPointerCapture(e.pointerId); const [x, y] = at(e); if (xs.length >= most) xs.shift(); xs.push([x, y, x, y]); drag = [x, y]; });
  layer.addEventListener("pointermove", (e) => { if (!drag) return; const [x, y] = at(e); xs[xs.length - 1] = [Math.min(drag[0], x), Math.min(drag[1], y), Math.max(drag[0], x), Math.max(drag[1], y)]; draw(); });
  layer.addEventListener("pointerup", () => { if (!drag) return; drag = null; const b = xs.at(-1); if (b[2] - b[0] < .03 || b[3] - b[1] < .03) xs.pop(); xs = xs.map((v) => v.map((n) => Math.round(n * 1000) / 1000)); draw(); onchange?.(xs); });
  (async () => {
    try {
      const r = await fetch(`/api/cameras/${encodeURIComponent(cameraId)}/picture`);
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || "no picture from this camera yet");
      pic = h("img", { src: URL.createObjectURL(await r.blob()), alt: "What this camera sees", draggable: "false" });
      fill(el, pic, layer); draw();
    } catch (e) { fill(el, h("p.dim.none", `${e.message[0].toUpperCase()}${e.message.slice(1)}.`)); }
  })();
  return { el, get value() { return xs; } };
}
export { api, $ };
