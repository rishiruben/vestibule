import { h, plural } from "../lib.js";
import { state, switches } from "../main.js";

export default function more() {
  const el = h("div"), xs = () => [["things", "Things", "Where things are, or were last seen"], ["alerts", "Alerts", "What you want to hear about"], ["plants", "Plants", state.thirsty ? `${plural(state.thirsty, "plant")} ${state.thirsty === 1 ? "needs" : "need"} water` : "Watering, and how they look"], ["workouts", "Workouts", "Count reps with a camera"], ["settings", "Settings", "Cameras, your household, phones, privacy"]];
  el.append(h("div.head", h("h1", "More")), h("ul.menu", xs().map(([k, n, t]) => h("li", h("a", { href: `#/${k}` }, h("b", n), h("span.dim", t))))), h("div.inmore"));
  const draw = () => el.lastChild.replaceChildren(switches());
  draw();
  return { el, refresh: () => setTimeout(draw, 400) };
}
