// Someone's at the door: what an agent asks for, why, and your answer.
import { h, post, run, toast, cap, list, KIND, pick, del } from "./lib.js";

const hours = (n) => (n < 1 ? `${Math.round(n * 60)} minutes` : n === 1 ? "an hour" : n % 24 === 0 && n >= 48 ? `${n / 24} days` : `${n} hours`);

export function requestCard(q, onchange) {
  let some = null;                                   // set once you choose to share only part of it
  const answer = (how) => async (e) => {
    const body = { for: how, ...(some ? { kinds: some.kinds(), cameras: some.cameras() } : {}) };
    const r = await run(e.currentTarget, () => post(`/api/requests/${q.id}/yes`, body));
    if (r) { toast(r.until ? `${q.name} can see it until ${r.until.replace("today at ", "")}` : `${q.name} can see it from now on`); onchange(); }
  };
  const no = async (e) => { const r = await run(e.currentTarget, () => post(`/api/requests/${q.id}/no`)); if (r) { toast(`${q.name} was told no`); onchange(); } };
  const partly = h("div.partly", { hidden: true });
  const choose = () => {
    const kinds = q.kinds.map((k) => pick(k === "pictures" ? "Blurred pictures" : KIND[k], { value: k, checked: true })), cams = q.cameras.length > 1 ? q.cameras.map((c) => pick(`${c.name}, ${c.room}`, { value: c.id, checked: true })) : [];
    const read = (xs) => xs.map((x) => x.querySelector("input")).filter((i) => i.checked).map((i) => i.value);
    some = { kinds: () => read(kinds), cameras: () => (cams.length ? read(cams) : undefined) };
    partly.replaceChildren(h("div.picks", kinds), ...(cams.length ? [h("div.picks", cams)] : []));
    partly.hidden = false; part.remove();
  };
  const can = !q.no_camera, first = q.hours ? hours(q.hours) : "an hour";
  const part = can && (q.kinds.length > 1 || q.cameras.length > 1) ? h("button.link.small", { onclick: choose }, "Share only part of it") : null;
  const what = q.words.replace(/, for [^,]*$/, "");
  return h("section.ask-card", { "aria-label": `${q.name} is asking` },
    h("p.who", h("b", q.name), " would like to know"), h("p.want", cap(what)),
    q.reason && h("blockquote", q.reason),
    q.hidden_by_rule.length ? h("p.small.dim", `Even with a yes, the ${list(q.hidden_by_rule.map((x) => x.room))} stays private. Your house rule “${q.hidden_by_rule[0].rule}” covers it.`) : null,
    q.no_camera ? h("p.small.dim", `No camera covers the ${list(q.rooms)}, so there’s nothing to share. ${q.name} isn’t told that.`) : null,
    q.also_tells ? h("p.small", `With this, ${q.name} could also work out when nobody’s home.`) : null,
    q.raises_detail ? h("p.small.dim", `A yes also gives ${q.name} more detail than it has now.`) : null, partly,
    h("div.answers", can && h("button.btn.main", { onclick: answer(q.hours || "hour") }, `Yes, for ${first}`), can && h("button.btn", { onclick: answer("today") }, "Today"), can && h("button.btn", { onclick: answer("always") }, "Always"), h("button.btn", { onclick: no }, "No")), part);
}

export const endExtra = (x, onchange) => async (e) => { if (await run(e.currentTarget, () => del(`/api/extras/${x.id}`))) { toast("Ended"); onchange(); } };
