import { h, svg } from "./lib.js";

// The mark: a front door on a floor plan, standing open.
export const mark = () => svg("svg", { viewBox: "0 0 32 32", "aria-hidden": "true" },
  svg("path", { d: "M10 26V8a18 18 0 0 1 18 18z", fill: "var(--glass-2)" }), svg("path", { d: "M4 26h6M10 26V8M28 26h1", fill: "none", stroke: "currentColor", "stroke-width": 3.4, "stroke-linecap": "square" }));
export const brand = (href) => h(href ? "a.brand" : "div.brand", { href }, mark(), "Vestibule");
