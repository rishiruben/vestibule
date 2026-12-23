// Put the rooms where they are at home: drag to move, pull the corner to resize, arrow keys work too.
import { h, svg, fill, putJson, run, toast, choose, field, cap } from "./lib.js";
import { layout, structure } from "./plan.js";

const COLS = 12, MIN = 2, SPARE = 2;
const hit = (a, b) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;

export function planEditor(d, done) {
  const rooms = structuredClone(d.plan.rooms), door = { ...(d.plan.door || { room: Object.keys(rooms)[0], side: "right" }) }, withCamera = new Set(d.rooms.map((r) => r.room));
  const sheet = h("div.sheet"), foot = h("div.plan-foot"), el = h("div.plan-editor", sheet, foot);
  let L, dirty = false;
  const fits = (name, b) => b.x >= 0 && b.y >= 0 && b.w >= MIN && b.h >= MIN && b.x + b.w <= COLS && b.y + b.h <= 40 && !Object.entries(rooms).some(([n, o]) => n !== name && hit(b, o));
  function draw() {
    const w = sheet.clientWidth;
    if (!w) return;
    L = layout({ rooms, door }, w, { margin: w < 560 ? -20 : -60 });
    const rows = L.rows + SPARE, height = L.m.top + rows * L.uy + 8, s = svg("svg", { width: w, height, "aria-hidden": "true" });
    for (let i = 0; i <= COLS; i++) for (let j = 0; j <= rows; j++) s.append(svg("circle", { cx: L.X(i), cy: L.Y(j), r: 1.3, class: "dot" }));
    for (const b of Object.values(rooms)) s.append(svg("rect", { x: L.X(b.x), y: L.Y(b.y), width: b.w * L.ux, height: b.h * L.uy, class: "floor" }));
    s.append(structure(L));
    sheet.style.height = `${height}px`;
    fill(sheet, s, Object.entries(rooms).map(([n, b]) => piece(n, b)));
  }
  const place = (x, b) => { x.style.left = `${L.X(b.x)}px`; x.style.top = `${L.Y(b.y)}px`; x.style.width = `${b.w * L.ux}px`; x.style.height = `${b.h * L.uy}px`; };
  function piece(name, b) {
    const grip = h("span.grip", { "aria-hidden": "true" }), x = h("div.piece", { tabindex: 0, role: "group", "aria-label": `${name}: arrow keys move it, Shift and arrow keys resize it`, "data-room": name }, h("span.name", name), withCamera.has(name) ? null : h("button.link.small", { onclick: () => { delete rooms[name]; if (door.room === name) door.room = Object.keys(rooms)[0]; changed(); } }, "Remove"), grip);
    place(x, b);
    x.addEventListener("pointerdown", (e) => {
      if (e.target.closest("button")) return;
      e.preventDefault(); x.focus({ preventScroll: true }); x.setPointerCapture(e.pointerId);
      const from = { ...b }, sx = e.clientX, sy = e.clientY, size = e.target === grip;
      let to = { ...b };
      x.classList.add("held-up");
      const move = (m) => {
        const dx = Math.round((m.clientX - sx) / L.ux), dy = Math.round((m.clientY - sy) / L.uy);
        to = size ? { ...from, w: Math.max(MIN, Math.min(COLS - from.x, from.w + dx)), h: Math.max(MIN, from.h + dy) } : { ...from, x: Math.max(0, Math.min(COLS - from.w, from.x + dx)), y: Math.max(0, from.y + dy) };
        x.classList.toggle("clash", !fits(name, to)); place(x, to);
      };
      const up = () => { x.removeEventListener("pointermove", move); if (fits(name, to)) { rooms[name] = to; if (JSON.stringify(from) !== JSON.stringify(to)) changed(name); else draw(); } else { toast("Rooms can’t lie on top of each other"); draw(); } };
      x.addEventListener("pointermove", move); x.addEventListener("pointerup", up, { once: true }); x.addEventListener("pointercancel", draw, { once: true });
    });
    x.addEventListener("keydown", (e) => {
      const step = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[e.key];
      if (!step || e.target !== x) return;
      e.preventDefault();
      const to = e.shiftKey ? { ...b, w: b.w + step[0], h: b.h + step[1] } : { ...b, x: b.x + step[0], y: b.y + step[1] };
      if (fits(name, to)) { rooms[name] = to; changed(name); }
    });
    return x;
  }
  function changed(focus) { dirty = true; draw(); controls(); if (focus) sheet.querySelector(`[data-room="${CSS.escape(focus)}"]`)?.focus({ preventScroll: true }); }
  function controls() {
    const extra = h("input", { placeholder: "stairs", maxlength: 40, autocomplete: "off" }), names = Object.keys(rooms);
    const add = (e) => {
      e.preventDefault();
      const n = extra.value.trim().toLowerCase();
      if (!n || rooms[n]) return;
      for (let y = 0; y < 38; y++) for (let x = 0; x <= COLS - 3; x++) { const b = { x, y, w: 3, h: 2 }; if (fits(n, b)) { rooms[n] = b; changed(n); return; } }
    };
    const save = async (e) => {
      const y0 = Math.min(...Object.values(rooms).map((b) => b.y)), up = Object.fromEntries(Object.entries(rooms).map(([n, b]) => [n, { ...b, y: b.y - y0 }]));
      if (await run(e.currentTarget, () => putJson("/api/plan", { rooms: up, door, extra: names.filter((n) => !withCamera.has(n)) }), "That’s your home")) done();
    };
    fill(foot, h("div.row.top.gap", field("The front door is in the", h("div.row", h("div", choose(names.map((n) => [n, cap(n)]), door.room, { onchange: (e) => { door.room = e.target.value; changed(); } })), h("span", "on the"), h("div", choose([["left", "left"], ["right", "right"], ["top", "top"], ["bottom", "bottom"]], door.side, { "aria-label": "Side of the room", onchange: (e) => { door.side = e.target.value; changed(); } })))),
      h("form.field", { onsubmit: add }, h("label", { for: "extra-room" }, "A room without a camera"), h("div.row", h("div.other", (extra.id = "extra-room", extra)), h("button.btn", "Add")))),
      h("div.row", h("button.btn.main", { disabled: !dirty, onclick: save }, "Save the plan"), h("button.btn", { onclick: async (e) => { await run(e.currentTarget, () => putJson("/api/plan", {}), "Drawn again from the room names"); done(); } }, "Draw it for me")));
  }
  controls();
  new ResizeObserver(() => requestAnimationFrame(draw)).observe(sheet);
  return el;
}
