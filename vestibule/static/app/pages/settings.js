import { h, api, post, putJson, del, fill, part, run, ask, dialog, toast, toggle, waiting, problem, empty, choose, field, pick, cap, list, plural, icon, $ } from "../lib.js";
import { boxes } from "../boxes.js";
import { state, refreshState } from "../main.js";
import { planEditor } from "../plan-edit.js";

const PARTS = [["cameras", "Cameras"], ["plan", "Floor plan"], ["household", "Your household"], ["privacy", "Pictures and history"], ["devices", "Phones and laptops"], ["documents", "Email and files"], ["homeassistant", "Home Assistant"], ["model", "Local model"], ["look", "Appearance"]];
const DO = { cameras, plan, household, privacy, devices, documents, homeassistant, model, look };

export default function settings(ctx) {
  const [name] = ctx.args, here = name in DO ? name : "", body = h("div.set-body", waiting());
  const nav = h("nav.set-nav", { "aria-label": "Settings" }, h("ul", PARTS.map(([k, n]) => h("li", h("a", { href: `#/settings/${k}`, "aria-current": k === (here || "cameras") ? "page" : null }, n)))));
  const el = h("div.settings", { class: here ? "open" : "list" }, h("div.head", h("h1", "Settings")), h("div.set", nav, h("div.set-main", h("a.back", { href: "#/settings" }, "Settings"), body)));
  let refresh;
  DO[here || "cameras"](body, ctx).then((r) => { refresh = r; }, (e) => fill(body, problem(e, ctx.again)));
  return { el, refresh: (c) => refresh?.(c) };
}
const title = (t, text, ...more) => h("div.set-title", h("div", h("h2", t), text && h("p", text)), more);
const num = (v, props) => h("input", { type: "number", value: v ?? "", ...props });
const ago = (w) => (w || "").replace("today at ", "");

// ---------------------------------------------------------------- cameras
async function cameras(body) {
  const box = h("div"), rows = part(box);
  fill(body, title("Cameras", "Each camera watches one room. Its pictures are described on this computer and go nowhere else.", h("button.btn.main", { onclick: () => addCamera(load) }, "Add a camera")), box);
  async function load() {
    const { cameras: cs } = await api("/api/cameras");
    refreshState();
    rows(cs.map((c) => [c.camera, c.name, c.room, c.enabled, c.online, c.looking, c.source, c.problem, c.online ? "" : c.last_seen, c.password_set]), () => (cs.length ? h("ul.rules", cs.map((c) => h("li", { class: c.enabled ? "" : "off" }, h("div.grow", h("h3", c.name), h("p", `${cap(c.room)}. ${!c.enabled ? "Turned off." : c.online ? "Watching." : c.looking ? "Connected. Your model is looking at the first picture." : c.last_seen ? `No picture since ${ago(c.last_seen)}.` : c.source === "browser" ? "Waiting for the phone’s first picture." : "No picture yet."}`), c.problem && c.enabled ? h("p.small.bad", cap(c.problem)) : null),
      h("div.row", h("button.btn.small", { onclick: () => cameraDialog(c, load) }, "Set up"), toggle(`${c.name} is on`, c.enabled, async (on) => { await post(`/api/cameras/${c.camera}/${on ? "enable" : "disable"}`); load(); })))))
      : empty("No cameras yet", "An old phone on a shelf works, and so does a camera on your network that gives still pictures, like a Reolink.", h("button.btn.main", { onclick: () => addCamera(load) }, "Add a camera"))));
  }
  await load();
  return (c) => { if (["now", "events", "switches"].some((k) => c.has(k))) load(); };
}

export function addCamera(done) {
  const err = h("p.formerr", { role: "alert" }), name = h("input", { maxlength: 60, placeholder: "Kitchen shelf", autocomplete: "off" }), room = h("input", { maxlength: 40, placeholder: "kitchen", autocomplete: "off", list: "rooms" });
  let kind = "browser";
  const net = h("div.stack", { hidden: true }), url = h("input", { placeholder: "192.168.1.50", autocomplete: "off" }), type = choose([["reolink", "Reolink"], ["snapshot", "Another camera with a still-picture address"]], "reolink", { onchange: () => { url.placeholder = type.value === "reolink" ? "192.168.1.50" : "http://192.168.1.50/snapshot.jpg"; } }), user = h("input", { autocomplete: "off" }), pwd = h("input", { type: "password", autocomplete: "new-password" });
  net.append(field("What kind?", type), field("Its address at home", url), h("div.two", field("Username", user), field("Password", pwd)), h("p.small.dim", "The password is kept in a private file on this computer, not in the database."));
  const card = (k, n, t) => h("label.card", h("input", { type: "radio", name: "kind", checked: kind === k, onchange: () => { kind = k; net.hidden = k === "browser"; } }), h("span", h("b", n), h("small", t)));
  const dlg = dialog("Add a camera", h("form.stack", { onsubmit: async (e) => {
    e.preventDefault(); err.textContent = "";
    const r = await run(e.submitter, async () => {
      if (!room.value.trim()) { err.textContent = "Say which room it watches."; return null; }
      try {
        const { id } = await post("/api/cameras", { name: name.value.trim() || `${cap(room.value.trim())} camera`, room: room.value, source: kind === "browser" ? "browser" : type.value, url: url.value.trim() });
        if (kind !== "browser" && user.value && pwd.value) await putJson(`/api/cameras/${id}/password`, { user: user.value, password: pwd.value });
        return id;
      } catch (x) { err.textContent = x.message; return null; }
    });
    if (!r) return;
    dlg.close(); done?.(r);
    if (kind === "browser") pair(r, done); else testCamera(r);
  } }, h("fieldset.cards", h("legend.vh", "What is it?"), card("browser", "A phone or tablet", "Its browser sends pictures over your home network. Nothing to install."), card("net", "A camera on your network", "Vestibule asks it for a picture every so often.")), h("div.two", field("Which room?", room), field("Name", name)), h("datalist", { id: "rooms" }, ["living room", "kitchen", "hallway", "porch", "garage", "office", "bedroom", "nursery"].map((r) => h("option", { value: r }))), net, err, h("div.row", h("button.btn.main", "Add it"))));
  room.focus();
}

async function testCamera(id) {
  const box = h("div", waiting(0, 0)), dlg = dialog("Trying the camera", box, { foot: h("button.btn", { onclick: () => dlg.close() }, "Done") });
  const r = await post(`/api/cameras/${id}/test`).catch((e) => ({ ok: false, error: e.message }));
  fill(box, r.ok ? [h("p", h("b", "It works."), ` It sent a ${r.resolution.replace("x", " by ")} picture in ${r.seconds} seconds.`), h("div.picture", h("img", { src: `/api/cameras/${id}/picture`, alt: "What it sees" }))] : [h("p", h("b", "No picture. "), `${cap(r.error)}.`), h("p.dim", "Check the address, and that the username and password are the camera’s own. Then try again under Set up.")]);
}

async function pair(id, done) {
  const box = h("div.pairing", waiting(0, "tall")), dlg = dialog("Point the phone’s camera at this", box, { onclose: done, foot: h("button.btn", { onclick: () => dlg.close() }, "Done") });
  try {
    const r = await post(`/api/cameras/${id}/pair`);
    fill(box, r.phone_ready ? [h("div.qr", h("img", { src: `data:image/svg+xml,${encodeURIComponent(r.qr)}`, alt: "QR code that opens the camera page" })), h("div", h("ol.steps3", h("li", "Open the link on the phone. It warns about the certificate, because your own computer made it. Choose to go on."), h("li", "Allow the camera, and stand the phone where it sees the room."), h("li", "Keep the page open. The screen can dim.")), h("p.small.dim", "Only for this camera. Making a new code stops the old one."), h("button.btn.small", { onclick: async (e) => { const b = e.currentTarget; await navigator.clipboard?.writeText(r.link); b.textContent = "Copied"; } }, "Copy the link"))]
      : h("div", h("p", "Phones can’t reach Vestibule yet. Start it with this, then come back here:"), h("p", h("code", "vestibule start --phone")), h("p.small.dim", "It makes a certificate on this computer, because phones only allow their camera on secure pages.")));
  } catch (e) { fill(box, h("p.bad", e.message)); }
}

function cameraDialog(c, done) {
  const name = h("input", { value: c.name, maxlength: 60 }), room = h("input", { value: c.room, maxlength: 40 }), poll = num(c.poll_s, { min: 5, max: 3600 }), url = h("input", { placeholder: "Leave empty to keep it", autocomplete: "off" }), user = h("input", { autocomplete: "off" }), pwd = h("input", { type: "password", autocomplete: "new-password", placeholder: c.password_set ? "Leave empty to keep it" : "" }), err = h("p.formerr", { role: "alert" }), net = c.source !== "browser", masks = h("div");
  const dlg = dialog(c.name, h("form.stack", { onsubmit: async (e) => {
    e.preventDefault(); err.textContent = "";
    try {
      await api(`/api/cameras/${c.camera}`, "PATCH", { name: name.value, room: room.value, ...(net ? { poll_s: Number(poll.value), ...(url.value.trim() ? { url: url.value.trim() } : {}) } : {}) });
      if (net && pwd.value) await putJson(`/api/cameras/${c.camera}/password`, { user: user.value, password: pwd.value });
      dlg.close(); toast("Saved"); done();
    } catch (x) { err.textContent = x.message; }
  } }, h("div.two", field("Name", name), field("Room", room)), net ? [h("div.two", field("Address", url), field("Seconds between pictures", poll)), h("div.two", field("Username", user), field("Password", pwd))] : null, err,
  h("div.row", h("button.btn.main", "Save"), net ? h("button.btn", { type: "button", onclick: () => testCamera(c.camera) }, "Try it") : h("button.btn", { type: "button", onclick: () => { dlg.close(); pair(c.camera, done); } }, "Connect a phone")),
  h("details", { ontoggle: async (e) => { if (!e.target.open || masks.children.length) return; const m = await api(`/api/cameras/${c.camera}/privacy-masks`), b = boxes(c.camera, m.masks, { most: 12, solid: true, onchange: async (xs) => { try { await putJson(`/api/cameras/${c.camera}/privacy-masks`, { masks: xs }); toast("Saved"); } catch (x) { toast(x.message, { bad: true }); } } }); fill(masks, h("p.small.dim", "Drag over anything that should be solid black in every picture an agent gets, like a crib or a screen."), b.el); } }, h("summary", "Always black out part of the picture"), h("div.pad", masks)),
  h("div.ends", h("button.btn.danger", { type: "button", onclick: async () => { if (await ask(`Remove ${c.name}?`, "Everything it recorded is deleted too, including its pictures.", "Remove it")) { await run(null, () => del(`/api/cameras/${c.camera}`), "Removed"); dlg.close(); done(); } } }, "Remove this camera"))), { wide: true });
}

// ---------------------------------------------------------------- floor plan
async function plan(body, ctx) {
  const d = await api("/api/home");
  if (!d.rooms.length) { fill(body, title("Floor plan"), empty("Add a camera first", "Rooms appear on the plan as you add cameras to them.", h("a.btn.main", { href: "#/settings/cameras" }, "Add a camera"))); return null; }
  fill(body, title("Floor plan", "Drag a room to where it is at home, and pull its corner to resize it. It doesn’t have to be exact."), planEditor(d, () => ctx.go("")));
  return null;
}

// ---------------------------------------------------------------- household
async function household(body) {
  let d = await api("/api/household");
  const pr = d.profile, pets = h("div.pets"), people = num(pr.people, { min: 0, max: 30 });
  const petRow = (p) => h("div.row.pet-row", h("input", { value: p.name || "", placeholder: "Name", "aria-label": "Name", maxlength: 40 }), choose([["dog", "Dog"], ["cat", "Cat"], ["bird", "Bird"], ["rabbit", "Rabbit"], ["other", "Other"]].concat(["dog", "cat", "bird", "rabbit", "other"].includes(p.kind) ? [] : [[p.kind, cap(p.kind)]]), p.kind, { "aria-label": "Kind" }), h("button.btn.small", { type: "button", "aria-label": "Remove this pet", onclick: (e) => e.currentTarget.parentElement.remove() }, "Remove"));
  for (const p of pr.pets) for (let i = 0; i < p.count; i++) pets.append(petRow({ ...p, name: i ? "" : p.name }));
  const views = d.cameras.map((c) => [c.id, h("input", { value: pr.cameras[c.id]?.in_view || "", placeholder: "sofa, bookshelf, TV", maxlength: 200 }), c]);
  const save = async (e) => {
    e.preventDefault();
    const count = new Map();
    for (const r of pets.children) { const [n, k] = [r.children[0].value.trim(), r.children[1].value], key = n ? `${k}|${n}` : k; count.set(key, { kind: k, name: n, count: (count.get(key)?.count || 0) + 1 }); }
    const now = (await api("/api/household")).profile;
    d = await run(e.submitter, () => putJson("/api/household", { ...now, people: people.value === "" ? null : Number(people.value), pets: [...count.values()], no_pets: !count.size, cameras: Object.fromEntries(views.map(([id, i]) => [id, { in_view: i.value }])) }), "Saved") || d;
  };
  const learned = h("div"), fixes = part(learned), drawFixes = () => fixes(d.corrections, () => (d.corrections.length ? h("section.sect", h("h2", "What you’ve corrected"), h("ul.things", d.corrections.map((c) => h("li", h("div.line", h("span.what", `“${cap(c.wrong)}”`), h("span", c.right ? `is ${c.right}` : "isn’t there"), h("span.where", c.camera || "", " ", h("button.link.small", { onclick: async (e) => { d = await run(e.currentTarget, () => del(`/api/corrections/${c.id}`)) || d; drawFixes(); } }, "Forget"))))))) : null));
  fill(body, title("Your household", "Your model describes better what it knows to expect. This stays here, and agents never see it."),
    h("form.stack", { onsubmit: save }, field("How many people live here?", people), h("fieldset", h("legend", "Pets"), pets, h("div", h("button.btn.small", { type: "button", onclick: () => { pets.append(petRow({ kind: "dog" })); pets.lastChild.querySelector("input").focus(); } }, "Add a pet"))),
      views.length ? h("fieldset", h("legend", "What’s always in view?"), h("p.small.dim", "Furniture you list here isn’t mistaken for something new."), views.map(([, i, c]) => field(c.name, i))) : null, h("div.row", h("button.btn.main", "Save"))), learned, await review());
  drawFixes();
  return null;
}

// Was it right? Checking a few pictures shows how well the model does in this home.
async function review() {
  const el = h("section.sect"), draw = async () => {
    const { items, checks } = await api("/api/review");
    const x = items[0], said = checks?.checked ? `Right ${checks.right} of the ${plural(checks.checked, "time")} you checked.` : "";
    fill(el, h("h2", "Was it right?"), h("p", `A few checks show how well your model sees in your home. ${said}`), x ? h("div.review", h("img", { src: `/api/frames/${x.frame}`, alt: "" }), h("div", h("h3", cap(x.text)), h("p.small.dim", `${x.camera}, ${x.when}`), h("div.row", h("button.btn", { onclick: (e) => run(e.currentTarget, () => post(`/api/events/${x.id}/confirm`)).then(draw) }, "Yes"), h("button.btn", { onclick: (e) => run(e.currentTarget, () => post(`/api/events/${x.id}/correct`, { nothing: true })).then(draw) }, "Not there"), h("form.row", { onsubmit: (e) => { e.preventDefault(); const v = e.target.elements[0].value.trim(); if (v) run(e.submitter, () => post(`/api/events/${x.id}/correct`, { right: v })).then(draw); } }, h("div.other", h("input", { "aria-label": "It was really", placeholder: "It was a…", maxlength: 60 })), h("button.btn", "Save"))))) : h("p.dim", "Nothing left to check. New pictures show up here as things are noticed."));
  };
  await draw();
  return el;
}

// ---------------------------------------------------------------- pictures and history
async function privacy(body) {
  const [s, hh] = await Promise.all([api("/api/settings"), api("/api/household")]), f = hh.frames;
  const set = (key) => async (e) => { try { await putJson("/api/settings", { [key]: e.target.value }); toast("Saved"); } catch (x) { toast(x.message, { bad: true }); } };
  const days = (v, forever) => { const o = [["7", "A week"], ["30", "A month"], ["90", "3 months"], ["365", "A year"], ...(forever ? [["forever", "Until I delete it"]] : [])], now = v == null ? "forever" : String(v); if (!o.some(([k]) => k === now)) o.unshift([now, plural(v, "day")]); return [o, now]; };
  const frames = (change) => putJson("/api/frames/settings", change);
  fill(body, title("Pictures and history", "What’s kept on this computer, and for how long."),
    f ? h("ul.rules", h("li", h("div.grow", h("h3", "Keep a picture when something changes"), h("p", `Encrypted, and only for you. ${f.saved ? `${plural(f.saved, "picture")} right now.` : "None right now."} Rooms you’ve made private, and moments a rule covers, never get one.`)), h("div.row", toggle("Keep pictures", f.enabled, async (on) => { await frames({ enabled: on }); }))),
      h("li", h("div.grow", h("h3", "Delete pictures after"), h("label.pick.small", h("input", { type: "checkbox", checked: f.keep_checked, onchange: (e) => frames({ keep_checked: e.target.checked }).then(() => toast("Saved"), (x) => toast(x.message, { bad: true })) }), h("span", "Keep the ones you’ve checked, to test models with"))), h("div.row", choose([1, 3, 7, 14, 30].concat([1, 3, 7, 14, 30].includes(f.retention_days) ? [] : [f.retention_days]).map((n) => [n, plural(n, "day")]), f.retention_days, { class: "slim", "aria-label": "Delete pictures after", onchange: (e) => frames({ retention_days: Number(e.target.value) }).then(() => toast("Saved"), (x) => toast(x.message, { bad: true })) }))),
      h("li", h("div.grow", h("h3", "Keep the written history for"), h("p", `Who, what and where, in words. ${s.events.toLocaleString("en")} lines${s.since ? ` since ${ago(s.since)}` : ""}.`)), h("div.row", choose(...days(s.history_days, true), { class: "slim", "aria-label": "Keep the written history for", onchange: set("history_days") }))),
      h("li", h("div.grow", h("h3", "Keep agents’ replies for"), h("p", "The exact words each agent got. After this, only the line that it asked stays.")), h("div.row", choose(...days(s.receipt_days, false), { class: "slim", "aria-label": "Keep replies for", onchange: set("receipt_days") })))) : null,
    h("section.sect.ends", h("div.row", h("button.btn.danger", { onclick: async (e) => { const b = e.currentTarget; if (await ask("Delete every picture?", "The written history stays. This can’t be undone.", "Delete the pictures")) { await run(b, () => post("/api/frames/delete-all"), "All pictures deleted"); privacy(body); } } }, "Delete every picture"), h("button.btn.danger", { onclick: async (e) => { const b = e.currentTarget; if (await ask("Delete the whole history?", "Every moment, alert and picture goes. Your cameras, agents and rules stay. This can’t be undone.", "Delete everything")) { await run(b, () => post("/api/history/forget", { everything: true }), "The history is gone"); privacy(body); } } }, "Delete the whole history"))));
  return null;
}

// ---------------------------------------------------------------- devices
async function devices(body) {
  const box = h("div"), rows = part(box);
  async function load() {
    const s = await api("/api/settings"), can = s.phone_url || location.protocol === "https:";
    rows([s.devices.map((d) => [d.id, d.name]), s.this_device, can, s.notify_url], () => [h("ul.rules", h("li", h("div.grow", h("h3", "This computer"), h("p", "The one Vestibule runs on. Always let in."))), s.devices.map((d) => h("li", h("div.grow", h("h3", d.name, d.id === s.this_device ? h("span.dim", " (this one)") : null), h("p", `Last used ${ago(d.seen)}`)), h("div.row", h("button.btn.small", { onclick: async (e) => { const b = e.currentTarget, me = d.id === s.this_device; if (await ask(me ? "Sign out here?" : `Sign out ${d.name}?`, "It needs a new code to get back in.", "Sign out")) { await run(b, () => (me ? post("/api/sign-out") : del(`/api/devices/${d.id}`))); if (me) location.reload(); else load(); } } }, "Sign out"))))),
      can ? null : h("p.callout", "To use Vestibule from your phone, start it with ", h("code", "vestibule start --phone"), ". It then also answers on your home network, over a secure connection."),
      notify(s)]);
  }
  fill(body, title("Phones and laptops", "Use Vestibule from another device at home. It stays signed in until you sign it out here.", h("button.btn.main", { onclick: () => newDevice(load) }, "Add a device")), box);
  await load();
  return null;
}
async function newDevice(done) {
  const box = h("div.pairing", waiting(0, "tall")), dlg = dialog("Point the device’s camera at this", box, { onclose: done, foot: h("button.btn", { onclick: () => dlg.close() }, "Done") });
  try {
    const r = await post("/api/devices", {});
    fill(box, r.link ? [h("div.qr", h("img", { src: `data:image/svg+xml,${encodeURIComponent(r.qr)}`, alt: "QR code that signs the device in" })), h("div", h("ol.steps3", h("li", "Open the link. The first time, the browser warns about the certificate, because your own computer made it. Choose to go on."), h("li", "That’s it. Add the page to the home screen to use it like an app.")), h("p.small.dim", `No camera on it? Open ${new URL(r.link).origin}/signin and type `, h("b", r.code), "."), h("p.small.dim", `The code works once, for ${r.minutes} minutes.`))]
      : h("div", h("p", "Other devices can’t reach Vestibule yet. Start it with this, then come back here:"), h("p", h("code", "vestibule start --phone"))));
  } catch (e) { fill(box, h("p.bad", e.message)); }
}
function notify(s) {
  const url = h("input", { value: s.notify_url, placeholder: "http://192.168.1.20:8123/api/webhook/…", autocomplete: "off" });
  return h("section.sect", h("h2", "Tell my phone when an agent asks"), h("p", "Vestibule sends a line to this address on your home network, for example a Home Assistant webhook that shows a notification."), h("form.row.top", { onsubmit: async (e) => { e.preventDefault(); if (await run(e.submitter, () => putJson("/api/settings", { notify_url: url.value.trim() }), "Saved")) s.notify_url = url.value.trim(); } }, h("div.grow", (url.setAttribute("aria-label", "Webhook address"), url)), h("button.btn", "Save"), h("button.btn", { type: "button", onclick: (e) => run(e.currentTarget, () => post("/api/settings/notify-test"), "Sent. Check your phone") }, "Try it")));
}

// ---------------------------------------------------------------- documents
async function documents(body) {
  const box = h("div");
  async function load() {
    const d = await api("/api/sources"), order = ["gmail", "drive", "files"];
    const row = (k) => { const s = d.sources[k], bad = /^failed/.test(s.last_result); return h("li", { class: s.enabled ? "" : "off" }, h("div.grow", h("h3", s.label), h("p", s.enabled ? (s.last_sync ? `${plural(s.documents, "document")}. Last looked ${ago(s.synced)}.` : "Not looked at yet.") : { gmail: "Any mailbox with IMAP, like Gmail. It’s only read, and nothing is marked as read.", drive: "Through the Google Drive folder on this computer.", files: "A folder on this computer." }[k]), bad ? h("p.small.bad", cap(s.last_result.replace(/^failed: /, ""))) : null), h("div.row", h("button.btn.small", { onclick: () => source(k, d, load) }, "Set up"), toggle(s.label, s.enabled, async (on) => { const c = s.config, ready = c.folder || (k === "gmail" && c.user && s.password_set) || (k === "drive" && c.token_file); if (on && !ready) { source(k, d, load); throw new Error("Fill in where it is first"); } await putJson(`/api/sources/${k}`, { enabled: on }); load(); }))); };
    fill(box, h("ul.rules", order.map(row)), Object.values(d.sources).some((s) => s.enabled) ? [h("div.row.sect", h("button.btn", { onclick: (e) => run(e.currentTarget, () => post("/api/sources/sync"), "Up to date").then(load) }, "Look now"), h("a.btn", { href: "#/agents" }, "Choose what each agent gets")), await preview()] : null);
  }
  fill(body, title("Email and files", "Copies are kept on this computer. No agent sees any of it until you allow it, per agent, as it is or with details removed."), box);
  await load();
  return null;
}
function source(k, d, done) {
  const s = d.sources[k], c = s.config, err = h("p.formerr", { role: "alert" }), f = {};
  const inp = (key, props) => (f[key] = h("input", { value: c[key] ?? "", autocomplete: "off", ...props }));
  const pwd = h("input", { type: "password", autocomplete: "new-password", placeholder: s.password_set ? "Leave empty to keep it" : "" });
  const parts = k === "gmail" ? [h("div.two", field("Your address", inp("user", { placeholder: "you@gmail.com" })), field("App password", pwd)), h("p.small.dim", "Not your normal password: Gmail makes one for apps under Security, App passwords. It’s kept in a private file on this computer."), h("details", h("summary", "Another mail provider"), h("div.two.pad", field("Mail server", inp("host", { placeholder: "imap.gmail.com" })), field("Mailbox", inp("mailbox", { placeholder: "INBOX" })))), field("How many days back?", inp("days", { type: "number", min: 1, max: 365, placeholder: "14" }))]
    : [field(k === "drive" ? "Your Google Drive folder" : "Which folder?", inp("folder", { placeholder: k === "drive" ? "~/Google Drive/My Drive" : "~/Documents/Household" }), k === "drive" ? "Install Google Drive for desktop and give the folder it makes. Google’s own Docs and Sheets need a token file instead." : "Text, Markdown, CSV, HTML and saved emails in it are read."), k === "drive" ? h("details", { open: !!c.token_file }, h("summary", "Use a token file"), h("div.pad", field("Token file with read-only access", inp("token_file", { placeholder: "~/.vestibule/drive.json" })))) : null];
  const ticks = Object.entries(d.details).map(([key, label]) => pick(label, { value: key, checked: s.redact.includes(key) }));
  const dlg = dialog(s.label, h("form.stack", { onsubmit: async (e) => {
    e.preventDefault(); err.textContent = "";
    await run(e.submitter, async () => {
      try {
        const config = { redact: ticks.map((t) => t.querySelector("input")).filter((i) => i.checked).map((i) => i.value) };
        for (const [key, i] of Object.entries(f)) if (i.value.trim() || c[key]) config[key] = i.type === "number" ? Number(i.value) || null : i.value.trim();
        if (config.days == null) delete config.days;
        await putJson(`/api/sources/${k}`, { enabled: false, config });
        if (pwd.value) await putJson("/api/sources/gmail/password", { password: pwd.value });
        await putJson(`/api/sources/${k}`, { enabled: true });
        const { results } = await post("/api/sources/sync", { source: k });
        if (/^failed/.test(results[k])) { await putJson(`/api/sources/${k}`, { enabled: false }); err.textContent = `${cap(results[k].replace(/^failed: /, ""))}.`; return; }
        dlg.close(); toast(`${s.label}: ${results[k]}`); done();
      } catch (x) { err.textContent = x.message; }
    });
  } }, parts, h("fieldset", h("legend", "“With details removed” takes out"), h("div.ticks.wide", ticks), d.local_model ? null : h("p.small.dim", "Names, addresses and health details need your local model. Until it runs, documents are held back instead.")), err, h("div.row.split", h("button.btn.main", "Save and look"), s.documents ? h("button.btn.danger", { type: "button", onclick: async () => { if (await ask("Delete the copies?", `The ${plural(s.documents, "document")} kept here from ${s.label} are deleted. The originals aren’t touched.`, "Delete the copies")) { await run(null, () => post("/api/documents/delete-all", { source: k }), "Deleted"); await putJson(`/api/sources/${k}`, { enabled: false }); dlg.close(); done(); } } }, "Delete the copies") : null)), { wide: true });
}
async function preview() {
  const { documents: docs } = await api("/api/documents"), on = state.agents;
  if (!docs.length) return null;
  const out = h("div"), who = choose(on.map((a) => [a.id, a.name]), on[0]?.id), show = async (x) => { if (!on.length) return; const r = await api(`/api/documents/${x.uid}/preview?agent=${who.value}`), n = on.find((a) => a.id === who.value).name; dialog(x.title || "Untitled", r.document ? [h("p.small.dim", `What ${n} gets`), h("pre.doc", h("span.glass", r.document.text))] : h("p", h("span.held.show", "Nothing"), h("small.dim", ` ${cap(r.held_back)}.`)), { wide: true }); };
  fill(out, h("section.sect", h("h2", "What would an agent get?"), on.length ? h("div.row", h("span", "Open one as"), h("div", who)) : h("p.dim", "Add an agent first."), h("ul.things", docs.slice(0, 20).map((x) => h("li", h("button.line", { onclick: () => show(x) }, h("span.what", h("b", x.title || "Untitled")), h("span.dim", x.author || ""), h("span.where", ago(x.when))))))));
  return out;
}

// ---------------------------------------------------------------- Home Assistant
async function homeassistant(body) {
  let d;
  const url = h("input", { placeholder: "http://homeassistant.local:8123", autocomplete: "off" }), token = h("input", { type: "password", autocomplete: "new-password" }), status = h("div"), rest = h("div");
  const load = async () => { d = await api("/api/ha"); draw(); };
  const save = (body_, said) => putJson("/api/ha", body_).then((r) => { d = r; draw(); if (said) toast(said); });
  const draw = () => {
    if (document.activeElement !== url) url.value = d.url;
    token.placeholder = d.token_set ? "Leave empty to keep it" : "";
    const ready = d.url && d.token_set, bad = /^failed/.test(d.last_result || "");
    fill(status, ready ? h("ul.rules", h("li", { class: d.on ? "" : "off" }, h("div.grow", h("h3", "Connected to Home Assistant"), h("p", { class: bad ? "bad" : "" }, bad ? cap(d.last_result.replace(/^failed: /, "")) : d.last_run_label ? `Last exchange ${ago(d.last_run_label)}. ${cap(d.last_result || "")}` : "Not tried yet.")), h("div.row", h("button.btn.small", { onclick: (e) => run(e.currentTarget, () => post("/api/ha/run"), "It works").then(load) }, "Try it"), toggle("Home Assistant", d.on, (on) => save({ on }))))) : null);
    fill(rest, ready ? [h("section.sect", h("h2", "What Home Assistant gets"), h("p", "Whatever one agent may see becomes sensors in Home Assistant, for your automations. House rules apply. Make an agent called Home Assistant to choose exactly what."), h("div.row", choose([["", "Nothing"], ...d.agents.map((a) => [a.id, `What ${a.name} may see`])], d.grant_id, { "aria-label": "What it gets", onchange: (e) => save({ grant_id: e.target.value }, "Saved").catch((x) => toast(x.message, { bad: true })) }))),
      h("section.sect", h("h2", "What Vestibule gets"), h("p", "Doors, locks and motion sensors show up in your day, in the room you pick."), d.entities.length ? h("ul.things", d.entities.map((x) => h("li", h("div.line", h("span.what", h("b", x.label || x.entity_id)), h("span.dim", cap(d.cameras.find((c) => c.id === x.camera_id)?.room || "")), h("span.where", h("button.link.small", { onclick: () => save({ entities: d.entities.filter((y) => y !== x) }) }, "Remove")))))) : null, h("div.row.pad", h("button.btn", { onclick: (e) => run(e.currentTarget, () => api("/api/ha/entities")).then((r) => r && add(r.entities)) }, "Add a sensor")))] : null);
  };
  const add = (all) => {
    const q = h("input", { type: "search", placeholder: "Find a sensor", "aria-label": "Find a sensor" }), room = choose(d.cameras.map((c) => [c.id, `${cap(c.room)}, ${c.name}`]), d.cameras[0]?.id), ul = h("ul.things.pickone"), have = new Set(d.entities.map((x) => x.entity_id));
    const show = () => fill(ul, all.filter((x) => !have.has(x.entity_id) && `${x.name} ${x.entity_id} ${x.kind}`.toLowerCase().includes(q.value.toLowerCase())).slice(0, 40).map((x) => h("li", h("button.line", { onclick: async () => { try { await save({ entities: [...d.entities, { entity_id: x.entity_id, camera_id: room.value, label: x.name }] }, `${x.name} added`); have.add(x.entity_id); show(); } catch (e) { toast(e.message, { bad: true }); } } }, h("span.what", h("b", x.name)), h("span.dim", x.kind), h("span.where", x.state)))));
    q.addEventListener("input", show); show();
    dialog("Add a sensor", d.cameras.length ? [field("It belongs to", room), q, ul] : h("p.dim", "Add a camera first: a sensor’s news goes into that camera’s room."));
  };
  fill(body, title("Home Assistant", "Sensors come in, and what you share with one agent goes out. Only an address at home works."), status, h("form.stack.pad", { onsubmit: (e) => { e.preventDefault(); run(e.submitter, () => save({ url: url.value.trim(), ...(token.value ? { token: token.value } : {}), on: true }).then(() => post("/api/ha/run")).then(load), "Connected").then(() => { token.value = ""; load(); }); } }, h("div.two", field("Its address", url), field("Access token", token)), h("p.small.dim", "Make a long-lived token in Home Assistant under your profile, Security. It’s kept in a private file on this computer."), h("div.row", h("button.btn.main", "Connect"))), rest);
  await load();
  return null;
}

// ---------------------------------------------------------------- the model
async function model(body) {
  const top = h("div"), rest = h("div");
  async function load(m) {
    m ??= await post("/api/model/check");
    fill(top, h("ul.rules", h("li", h("div.grow", h("h3", m.name || "No model chosen"), h("p", { class: m.up === false ? "bad" : "" }, m.up === false ? `Nothing answers at ${m.url}. Start Lemonade, then check again.` : m.has_model === false ? "The server runs, but this model isn’t downloaded." : m.up ? "Running on this computer. It describes pictures and puts answers into words." : "Not checked yet.")), h("div.row", h("button.btn.small", { onclick: (e) => run(e.currentTarget, () => post("/api/model/check")).then((r) => r && load(r)) }, "Check again")))), m.has_model === false ? h("p.callout", "Download it with ", h("code", `lemonade pull ${m.name}`)) : m.up === false ? h("p.callout", "Vestibule only uses a model on your own network. ", h("a", { href: "https://lemonade-server.ai", target: "_blank", rel: "noopener noreferrer" }, "Get Lemonade")) : null);
  }
  fill(body, title("Local model", "Everything your cameras see is described by a model at home. No picture is ever sent to a company."), top, rest);
  await load();
  const l = await api("/api/ladder").catch(() => null);
  if (l) {
    const n = l.checks?.checked || 0, have = l.models.filter((m) => m.downloaded).map((m) => m.id), out = h("div");
    const table = (r) => h("ul.things", r.results.map((x, i) => h("li", h("div.line", h("span.what", h("b", x.model)), h("span", h("span.meter", h("i", { style: { width: `${x.accuracy * 100}%` } })), ` ${x.correct} of ${x.checked} right`), h("span.where", x.p50_s ? `${x.p50_s} s a picture` : "")))));
    fill(rest, h("section.sect", h("h2", "Which model sees best here?"), h("p", n ? `Tests your models on the ${plural(n, "picture")} you’ve checked, so the answer is about your rooms and your light.` : "First check a few pictures, so there’s something to test on."), h("div.row", n && have.length ? h("button.btn", { onclick: (e) => run(e.currentTarget, () => post("/api/ladder/run", { models: have })).then((r) => r && fill(out, table(r))) }, `Test ${have.length === 1 ? have[0] : plural(have.length, "model")}`) : null, h("a.btn", { href: "#/settings/household" }, "Check pictures")), out));
  }
  return null;
}

// ---------------------------------------------------------------- appearance
async function look(body) {
  const now = localStorage.getItem("theme") || "";
  fill(body, title("Appearance", "On this device."), h("fieldset", h("legend.vh", "Theme"), [["", "Like the device"], ["light", "Light"], ["dark", "Dark"]].map(([v, n]) => h("label.pick", h("input", { type: "radio", name: "theme", checked: v === now, onchange: () => { v ? localStorage.setItem("theme", v) : localStorage.removeItem("theme"); dispatchEvent(new Event("themechange")); } }), h("span", n)))));
  return null;
}
export { list, icon, $ };
