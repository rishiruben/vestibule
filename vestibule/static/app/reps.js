import { h } from "./lib.js";

// One bar per rep, as tall as it was deep. Hollow: something was off.
export const reps = (s) => h("div.reps", { role: "img", "aria-label": `${s.reps.length} reps, ${s.reps.filter((r) => !r.flags.length).length} without a problem` },
  s.reps.map((r) => h("i", { class: r.flags.length ? "off" : "", title: `Rep ${r.n}: ${r.flags.map((f) => f.say).join(", ") || "good"}`, style: { height: `${Math.max(18, Math.min(100, r.rom ?? 80))}%` } })));
