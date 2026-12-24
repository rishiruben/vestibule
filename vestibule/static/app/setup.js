// A new home: what's there already, and the one thing to do next.
import { h, svg, post, putJson, icon, run, toast } from "./lib.js";
import { modelList } from "./model.js";
import { addCamera } from "./pages/settings.js";

export function setup(d, load) {
  const s = d.setup, m = s.model, done = (yes) => h("span.step", { class: yes ? "yes" : "" }, yes ? icon.check() : null);
  const plot = svg("svg", { viewBox: "0 0 420 260", class: "plot", role: "img", "aria-label": "An empty house with an open front door" },
    svg("rect", { x: 10, y: 10, width: 340, height: 240, class: "floor" }), svg("path", { d: "M350 150V10H10V250H350V204", class: "wall", fill: "none" }), svg("path", { d: "M350 150H404", class: "leaf", fill: "none" }), svg("path", { d: "M404 150A54 54 0 0 1 350 204", class: "swing" }));
  return h("div.setup", h("div", h("h1", "Nobody’s watching yet"), h("p.lead", "Vestibule lets you ask your home questions, and lets you decide what your agents may know about it. Your cameras’ pictures are looked at on this computer and go nowhere else."),
    h("ol.setsteps",
      h("li", done(m.up && m.has_model !== false), h("div", h("h2", "A model at home"), m.up === false ? [h("p", "Nothing answers yet at ", h("code", m.url), ". Install ", h("a", { href: "https://lemonade-server.ai", target: "_blank", rel: "noopener noreferrer" }, "Lemonade"), ", start it, and check again."), h("button.btn.small", { onclick: (e) => run(e.currentTarget, () => post("/api/model/check")).then((r) => { if (r?.up) toast("Found it"); load(); }) }, "Check again")]
        : m.has_model === false ? [h("p", "It describes what the cameras see, on this computer. Lemonade runs, but it doesn’t have this one yet."), modelList({ brief: true, onready: load })]
        : h("p", m.up ? `${m.name || "Your model"} is running. It describes what the cameras see.` : "Checking…"))),
      h("li", done(false), h("div", h("h2", "Your first camera"), h("p", "An old phone on a shelf will do. So will a camera on your network that gives still pictures."), h("div.row", h("button.btn.main", { onclick: () => addCamera(load) }, "Add a camera")))),
      h("li", done(s.rules_seen), h("div", h("h2", "House rules"), h("p", "Bedrooms, bathrooms and children are private from the start. ", h("a", { href: "#/rules" }, "See the rules")))),
      h("li", done(s.agents > 0), h("div", h("h2", "An agent, when you’re ready"), h("p", "Hermes or Claude can ask your home questions. They see nothing until you ", h("a", { href: "#/agents/new" }, "add one"), ".")))),
    h("p.small.dim", "Only looking around? ", h("code", "vestibule sample"), " opens a made-up home with a week of history.")), plot);
}
export { putJson };
