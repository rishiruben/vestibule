// The house, drawn as a floor plan. Walls come from the edges between rooms. Rooms an agent can look
// into have a window; seen through one agent's eyes, everything else is solid wall.
import { h, svg, cap, KIND } from "./lib.js";
import { people, pet } from "./glyphs.js";

const COLS = 12;

// Wall segments of a plan, in grid units: {v: upright?, at, a, b, rooms: [one or two]}
export function segments(rooms) {
  const cell = new Map(), names = Object.keys(rooms);
  let rows = 0;
  for (const n of names) { const b = rooms[n]; rows = Math.max(rows, b.y + b.h); for (let x = b.x; x < b.x + b.w; x++) for (let y = b.y; y < b.y + b.h; y++) cell.set(`${x},${y}`, n); }
  const out = [];
  const walk = (v, lines, steps, at) => {
    for (let i = 0; i <= lines; i++) {
      let cur = null;
      for (let j = 0; j <= steps; j++) {
        const [p, q] = j < steps ? at(i, j) : [];
        const key = p === q ? "" : [p || "", q || ""].join("|");
        if (cur && cur.key !== key) { out.push({ v, at: i, a: cur.a, b: j, rooms: cur.key.split("|").filter(Boolean) }); cur = null; }
        if (key && !cur) cur = { key, a: j };
      }
    }
  };
  walk(true, COLS, rows, (i, j) => [cell.get(`${i - 1},${j}`), cell.get(`${i},${j}`)]);
  walk(false, rows, COLS, (i, j) => [cell.get(`${j},${i - 1}`), cell.get(`${j},${i}`)]);
  return { rows, segs: out };
}

// One way through between neighbours, so every room can be reached from the front door.
function openings(segs, from) {
  const inner = segs.filter((s) => s.rooms.length === 2), seen = new Set([from]), out = [];
  for (const queue = [from]; queue.length;) {
    const here = queue.shift(), best = new Map();
    for (const s of inner) if (s.rooms.includes(here)) {
      const other = s.rooms.find((r) => r !== here);
      if (!seen.has(other) && (!best.has(other) || s.b - s.a > best.get(other).b - best.get(other).a)) best.set(other, s);
    }
    for (const [other, s] of best) { seen.add(other); queue.push(other); out.push(s); }
  }
  return out;
}

const SIDE = { right: (s, b) => s.v && s.at === b.x + b.w, left: (s, b) => s.v && s.at === b.x, top: (s, b) => !s.v && s.at === b.y, bottom: (s, b) => !s.v && s.at === b.y + b.h };
const longest = (xs) => xs.reduce((m, s) => (!m || s.b - s.a > m.b - m.a ? s : m), null);
function frontDoor(plan, segs) {
  const outer = segs.filter((s) => s.rooms.length === 1), room = plan.door?.room, box = plan.rooms[room];
  if (box) {
    for (const side of [plan.door.side, "right", "bottom", "left", "top"]) {
      const s = longest(outer.filter((o) => o.rooms[0] === room && SIDE[side](o, box)));
      if (s) return { s, side, room };
    }
  }
  const s = longest(outer);
  if (!s) return null;
  const b = plan.rooms[s.rooms[0]];
  return { s, room: s.rooms[0], side: Object.keys(SIDE).find((k) => SIDE[k](s, b)) };
}

export function layout(plan, width, { margin = 0, flat = false, phone = width < 560 } = {}) {
  const { rows, segs } = segments(plan.rooms), door = frontDoor(plan, segs);
  const out = door ? (phone ? 62 : 104) + margin : 8;
  const m = { left: 8, right: 8, top: 8, bottom: 8 };
  if (door) m[door.side] = door.side === "right" || door.side === "left" ? out : phone ? 74 : 88;
  const ux = (width - m.left - m.right) / COLS, uy = flat ? Math.max(30, ux * 1.08) : phone ? Math.max(50, Math.min(62, ux * 2)) : Math.max(46, Math.min(74, ux * .98));
  return { rows, segs, door, m, ux, uy, phone, X: (i) => m.left + i * ux, Y: (j) => m.top + j * uy, width, height: m.top + m.bottom + rows * uy };
}

// Lines, windows and the front door. `glazed` are the rooms an agent can look into.
export function structure(L, { glazed = new Set(), open = true, doorway = true } = {}) {
  const { segs, door, X, Y, ux, uy, phone } = L, T = phone ? 5.5 : 7, g = svg("g"), top = svg("g");
  const px = (s, t) => (s.v ? [X(s.at), Y(t)] : [X(t), Y(s.at)]);
  const line = (s, a, b, cls) => { const [x1, y1] = px(s, a), [x2, y2] = px(s, b); return svg("line", { x1, y1, x2, y2, class: cls }); };
  const unit = (s) => (s.v ? uy : ux);
  const through = new Set(door ? openings(segs, door.room) : []);
  const windows = new Map();
  for (const room of glazed) {
    let best = null;
    for (const s of segs) if (s.rooms.length === 1 && s.rooms[0] === room) {
      // Beside the front door there's only half the wall.
      const [a, b] = door && door.s === s ? [s.a, (s.a + s.b) / 2 - 24 / unit(s)] : [s.a, s.b];
      if (!best || (b - a) * unit(s) > best.len) best = { s, a, b, len: (b - a) * unit(s) };
    }
    if (best && best.len > 34) windows.set(best.s, best);
  }
  for (const s of segs) {
    const gaps = [], mid = (s.a + s.b) / 2;
    if (s.rooms.length === 2) {
      if (through.has(s)) { const w = Math.min(phone ? 22 : 34, (s.b - s.a) * unit(s) * .6) / unit(s) / 2; gaps.push([mid - w, mid + w]); }
    } else {
      if (door && door.s === s && doorway) { const w = (phone ? 15 : 21) / unit(s); gaps.push([mid - w, mid + w, "door"]); }
      const win = windows.get(s);
      if (win) { const c = (win.a + win.b) / 2, w = Math.min(win.len * .56, 118) / unit(s) / 2; gaps.push([c - w, c + w, "glass"]); }
    }
    let at = s.a;
    for (const [a, b, what] of gaps.sort((p, q) => p[0] - q[0])) {
      g.append(line(s, at, a, s.rooms.length === 2 ? "wall in" : "wall"));
      if (what === "glass") {
        const [x1, y1] = px(s, a), [x2, y2] = px(s, b);
        top.append(svg("rect", { x: Math.min(x1, x2) - (s.v ? T / 2 : 0), y: Math.min(y1, y2) - (s.v ? 0 : T / 2), width: s.v ? T : x2 - x1, height: s.v ? y2 - y1 : T, class: "pane" }),
          svg("line", { x1, y1, x2, y2, class: "mull" }));
      }
      if (what === "door") {
        const [hx, hy] = px(s, a), [cx, cy] = px(s, b), size = Math.hypot(cx - hx, cy - hy), side = door.side, out = side === "right" || side === "bottom" ? 1 : -1;
        const [ox, oy] = s.v ? [hx + out * size, hy] : [hx, hy + out * size];
        g.append(svg("path", { d: `M${ox} ${oy}A${size} ${size} 0 0 ${side === "right" || side === "top" ? 1 : 0} ${cx} ${cy}`, class: "swing" }),
          svg("line", { x1: hx, y1: hy, x2: cx, y2: cy, class: "leaf", style: { "transform-origin": `${hx}px ${hy}px`, transform: `rotate(${open ? (side === "right" || side === "top" ? -90 : 90) : 0}deg)` } }));
        L.doorAt = { hx, hy, cx, cy, size, side, out, v: s.v };
      }
      at = b;
    }
    g.append(line(s, at, s.b, s.rooms.length === 2 ? "wall in" : "wall"));
  }
  g.append(top);
  return g;
}

export const roomBox = (L, b) => ({ left: `${L.X(b.x)}px`, top: `${L.Y(b.y)}px`, width: `${b.w * L.ux}px`, height: `${b.h * L.uy}px` });

const whole = (time) => time.replace(/ (?=[ap]m\b)/, "\u00a0");          // "7:52 pm" stays on one line
const seen = (yes, text, why) => (yes ? h("span", text) : h("span.held", { title: why }, text));

function contents(r, d, small) {
  if (!r) return [h("span.say.none", "No camera")];
  const lens = d.as, bits = [];
  if (lens && !r.sees) return [h("span.say", r.why.replace("House rule: ", "House rule: "))];
  if (r.not_recorded) return [h("span.say.none", "Nothing is recorded here")];
  if (r.looking) return [h("span.say.none", "Looking at the first picture")];
  if (!r.online) return [h("span.say.none", !r.updated ? "No picture yet" : `Camera off since ${whole((r.cameras.map((c) => c.last_seen).filter(Boolean).at(-1) || "").replace("today at ", ""))}`)];
  const fact = (part, text) => r.facts?.find((f) => f.part === part && (text === undefined || f.text.startsWith(text)));
  const folk = h("span.folk");
  if (r.people) {
    const f = lens && fact("people");
    if (!f || f.sees) folk.append(...people(r.people)); else folk.append(h("span.blot", { title: f.why, "aria-label": `Hidden: ${f.text}. ${f.why}` }));
  }
  for (const p of r.pets) {
    const f = lens && fact("pet", p.pet);
    if (!f || f.sees) folk.append(pet(p.pet, p.doing)); else folk.append(h("span.blot.s", { title: f.why, "aria-label": `Hidden: ${f.text}. ${f.why}` }));
  }
  if (lens && !r.then && !r.people && fact("people") && !fact("people").sees) folk.append(h("span.blot", { title: fact("people").why, "aria-label": "Hidden: whether anyone is here" }));
  if (folk.children.length) bits.push(folk);
  if (small) return bits;
  if (!r.then && !r.people && !r.pets.length && (!lens || fact("people")?.sees)) bits.push(h("span.say.none", lens ? "Nobody" : r.quiet ? `Quiet since ${whole(r.quiet.replace("today at ", "").replace(" at ", ", "))}` : "Quiet"));
  const words = r.doing.map((a) => [a, "activity"]);
  if (!words.length && !r.people) for (const p of r.pets) if (p.doing) words.push([p.doing, "pet", p.pet]);
  if (words.length) {
    bits.push(h("span.say", words.slice(0, 2).map(([w, part, who], i) => {
      const t = w.replace(/\btv\b/g, "TV").replace(/^lying$/, "lying down"), f = lens && fact(part, who || w);
      return [i ? ", " : "", lens ? seen(f?.sees, t, f?.why) : t];
    })));
  }
  for (const t of r.news || []) { const f = lens && fact("news", t); bits.push(h("span.say.news", lens ? seen(f?.sees, t, f?.why) : t)); }
  const wanted = r.items.filter((x) => d.wanted?.has(x.item)).slice(0, 2);
  for (const it of wanted) {
    const f = lens && fact("object", it.item);
    bits.push(h("span.thing", lens ? seen(f?.sees, `${it.item}, ${it.where}`, f?.why) : [h("b", it.item), it.where ? ` ${it.where}` : ""]));
  }
  if (r.private && !lens) bits.push(h("span.tag", { title: r.private }, "Private"));
  return bits;
}

// "H", or "He" and "Ho" when two agents share a letter.
export function initials(name, all) {
  const n = name.trim(), one = n[0].toUpperCase();
  return all.filter((a) => a.name.trim()[0].toUpperCase() === one).length > 1 ? one + (n[1] || "").toLowerCase() : one;
}

export function drawPlan(d, width, { onroom, ondoor, onagent, phone }) {
  const rooms = new Map(d.rooms.map((r) => [r.room, r])), agents = d.agents || [], asking = new Set((d.requests || []).map((q) => q.agent));
  const L = layout(d.plan, width, { phone }), lens = d.as;
  const glazed = new Set(d.rooms.filter((r) => (lens ? r.sees : r.seen_by.some((a) => !a.paused))).map((r) => r.room));
  const drawing = svg("svg", { width: L.width, height: L.height, viewBox: `0 0 ${L.width} ${L.height}`, "aria-hidden": "true" });
  for (const [name, b] of Object.entries(d.plan.rooms)) {
    const r = rooms.get(name);
    drawing.append(svg("rect", { x: L.X(b.x), y: L.Y(b.y), width: b.w * L.ux, height: b.h * L.uy, class: `floor${lens ? (r?.sees ? " lit" : " shut") : !r ? " bare" : ""}` }));
    if (r && !lens && !r.online) drawing.append(svg("rect", { x: L.X(b.x), y: L.Y(b.y), width: b.w * L.ux, height: b.h * L.uy, fill: "url(#hatch)" }));
  }
  drawing.append(svg("defs", svg("pattern", { id: "hatch", width: 7, height: 7, patternUnits: "userSpaceOnUse", patternTransform: "rotate(45)" }, svg("line", { x1: 0, y1: 0, x2: 0, y2: 7, class: "hatch" }))));
  drawing.append(structure(L, { glazed, open: d.door.open }));
  const plan = h("div.plan", { class: `${lens ? "seen" : ""} ${L.phone ? "phone" : ""}`, style: { height: `${L.height}px` } }, drawing);
  for (const [name, b] of Object.entries(d.plan.rooms)) {
    const r = rooms.get(name), wpx = b.w * L.ux, small = wpx < 84 || b.h * L.uy < 88;
    const label = [cap(name), r?.people ? `${r.people} ${r.people === 1 ? "person" : "people"}` : "", ...(r?.doing || []), ...(r?.pets || []).map((p) => p.pet)].filter(Boolean).join(", ");
    plan.append(h("button.room", { "data-key": `room-${name}`, class: `${small ? "small" : ""} ${lens ? (r?.sees ? "lit" : "shut") : ""}`, style: roomBox(L, b), "aria-label": label, onclick: () => onroom(name) },
      h("span.name", name), contents(r, d, small)));
  }
  const at = L.doorAt;
  if (at) {
    const pad = 6, x = Math.min(at.hx, at.cx, at.v ? at.hx + at.out * at.size : at.hx) - pad, y = Math.min(at.hy, at.cy, at.v ? at.hy : at.hy + at.out * at.size) - pad;
    if (ondoor) plan.append(h("button.doorway", { "data-key": "doorway", style: { left: `${x}px`, top: `${y}px`, width: `${at.size + pad * 2}px`, height: `${at.size + pad * 2}px` },
      "aria-label": d.door.open ? "The door is open to your agents. Close it" : "The door is closed to all agents. Open it", title: d.door.open ? "Close the door to all agents" : "Open the door", onclick: ondoor }));
    // The agents stand outside, in line from the door. Whoever is asking stands at the front.
    const queue = [...agents].sort((p, q) => asking.has(q.id) - asking.has(p.id)).slice(0, 6), r = L.phone ? 12 : 14, step = r * 2 + (L.phone ? 6 : 9);
    queue.forEach((a, i) => {
      const [ax, ay] = at.v ? [at.hx + at.out * (at.size + r + (L.phone ? 6 : 12)), at.hy + at.size / 2 + (i - (queue.length - 1) / 2) * step] : [at.hx + at.size / 2 + (i - (queue.length - 1) / 2) * step, at.hy + at.out * (at.size + r + 8)];
      plan.append(h("a.agent", { "data-key": `agent-${a.id}`, href: `#/agents/${a.id}`, class: `${asking.has(a.id) ? "knocks" : ""} ${a.paused || !d.door.open ? "off" : ""} ${lens?.id === a.id ? "me" : ""}`,
        style: { left: `${Math.min(L.width - r * 2 - 1, Math.max(1, ax - r))}px`, top: `${ay - r}px`, width: `${r * 2}px`, height: `${r * 2}px` }, title: a.name + (asking.has(a.id) ? " is asking for something" : a.paused ? " (paused)" : ""), "aria-label": a.name, onclick: onagent && ((e) => onagent(e, a)) }, initials(a.name, agents)));
    });
  }
  return plan;
}
export { KIND };
