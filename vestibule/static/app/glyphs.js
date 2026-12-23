// People and pets, small and solid, the way they'd be stamped on a drawing.
import { svg } from "./lib.js";

const G = (w, label, d, more) => svg("svg", { width: w, height: 20, viewBox: `0 0 ${w} 20`, class: "glyph", role: "img", "aria-label": label }, svg("path", { d }), more);

export const person = () => G(15, "person", "M1 19.5v-3C1 12.6 3.6 10.6 7.5 10.6S14 12.6 14 16.5v3z", svg("circle", { cx: 7.5, cy: 5.2, r: 4.1 }));

const DOWN = /sleep|asleep|curl|rest|lying|laying|lie|nap/i;
export function pet(kind, doing = "") {
  const low = DOWN.test(doing);
  if (kind === "dog") return low
    ? G(28, "dog", "M2.4 14.6C2.6 11.6 6 10.4 10 10.6l6.4.6 1-5.4 2.4 1.7h2.7l3.6 2.1-.6 2-3.4.6-.8 2.4 3.6.6v2.6H4.6c-1.6 0-2.4-1-2.2-2.6z")
    : G(28, "dog", "M2.2 3.4l2.7 4.2h11.6l1.2-5 2.6 1.9h2.6l3.5 2.3-.7 2.1-3.8.5-.9 3v6.8h-2.7l-.5-5.3H9.4l-.9 5.3H5.8l-.3-7-1.9-3z");
  if (kind === "cat") return low
    ? G(26, "cat", "M3 17.8c-1.6-3.8 1.4-7.2 6-7.2h4.6l.4-4.4 2.4 1.9h2.4l2.3-1.9.5 5.2-1.6 2.2.6 4.2z")
    : G(26, "cat", "M2.6 2.2c-.6 3 .5 5.6 2.8 6.6h8.4l.4-5.2 2.4 1.9h2.4l2.3-1.9.4 5-1.9 2.4-.5 8.3h-2.4l-.5-4.9H9.3l-.7 4.9H6.2l-.4-6C2.6 11.2.8 7.4 1 2.4z");
  return G(20, kind, "M3 15.4C3 11.4 6 9 10 9s7 2.4 7 6.4c0 1.6-1 2.4-2.6 2.4H5.6C4 17.8 3 17 3 15.4z", svg("circle", { cx: 13.6, cy: 7, r: 3.2 }));
}
export const people = (n) => Array.from({ length: Math.min(n, 6) }, person);
