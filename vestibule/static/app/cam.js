// This phone as a camera. Every few seconds it compares what it sees with the last picture it sent, and
// sends a new one only when something changed. After a minute the screen goes dark, so it can stand on
// a shelf all day.
import { h, fill, cap } from "./lib.js";
import { brand } from "./brand.js";

const main = document.getElementById("main"), synthetic = new URLSearchParams(location.search).has("synthetic");   // test mode: a drawn scene, never the real camera
const store = { get(k) { try { return localStorage.getItem(k); } catch { return null; } }, set(k, v) { try { localStorage.setItem(k, v); } catch { /* private window */ } } };
// The link carries this camera's token (#cam=<id>&token=<token>): kept in this browser, and taken out of the address bar.
const link = new URLSearchParams(location.hash.slice(1));
if (link.get("cam") && link.get("token")) { store.set("vst_cam", link.get("cam")); store.set("vst_token", link.get("token")); store.set("vst_on", ""); history.replaceState(null, "", location.pathname + location.search); }
const cam = store.get("vst_cam") || link.get("cam"), token = store.get("vst_token") || link.get("token");

const W = 768, TW = 64, TH = 48, CHANGED = 6, HEARTBEAT = 60000, DARK_AFTER = 60000;
const canvas = h("canvas"), tiny = h("canvas", { width: TW, height: TH }), view = h("canvas"), video = h("video", { playsinline: true, muted: true });
video.muted = true;
let who = null, stream = null, on = false, timer, last = null, lastSent = 0, lastNews = 0, t0 = performance.now(), lock, dark, drift;

const call = (path, body) => fetch(`/api/cameras/${encodeURIComponent(cam)}/${path}`, { method: "POST", headers: { "X-Camera-Token": token, ...(body ? { "Content-Type": "image/jpeg" } : {}) }, body });
async function send(path, body) {
  let r;
  try { r = await call(path, body); } catch { throw new Error("Can’t reach Vestibule. Trying again."); }
  if (r.status === 401) throw new Error("This link was replaced by a newer one. Open the new link on this phone.");
  if (!r.ok) throw new Error("Vestibule had a problem. Trying again.");
  return r.json();
}

function drawn(g, w, h2) {                             // a room with a figure that comes and goes
  const t = (performance.now() - t0) / 1000;
  g.fillStyle = "#c9c2b5"; g.fillRect(0, 0, w, h2); g.fillStyle = "#8a6f52"; g.fillRect(0, h2 * .75, w, h2 * .25); g.fillStyle = "#5b7f95"; g.fillRect(w * .55, h2 * .45, w * .35, h2 * .3);
  if (Math.floor(t / 20) % 2 === 0) { g.fillStyle = "#2b3a8c"; g.fillRect(w * .2, h2 * .3, w * .12, h2 * .45); }
}
function grab() {
  let w = W, h2 = Math.round(W * .75);
  if (!synthetic) {
    if (!video.videoWidth) return null;
    const s = Math.min(1, W / Math.max(video.videoWidth, video.videoHeight));
    w = Math.round(video.videoWidth * s); h2 = Math.round(video.videoHeight * s);
  }
  canvas.width = w; canvas.height = h2;
  const g = canvas.getContext("2d");
  if (synthetic) { drawn(g, w, h2); view.width = w; view.height = h2; view.getContext("2d").drawImage(canvas, 0, 0); } else g.drawImage(video, 0, 0, w, h2);
  const t = tiny.getContext("2d", { willReadFrequently: true });
  t.drawImage(canvas, 0, 0, TW, TH);
  const px = t.getImageData(0, 0, TW, TH).data, out = new Uint8Array(TW * TH);
  for (let i = 0; i < out.length; i++) out[i] = (px[i * 4] * .299 + px[i * 4 + 1] * .587 + px[i * 4 + 2] * .114) | 0;
  return out;
}
const diff = (a, b) => { if (!a) return 255; let s = 0; for (let i = 0; i < a.length; i++) s += Math.abs(a[i] - b[i]); return s / a.length; };

async function look() {
  clearTimeout(timer);
  if (!on) return;
  try {
    const now = performance.now(), g = grab();
    if (g && diff(last, g) < CHANGED && now - lastSent < HEARTBEAT) { await send("same"); say(quiet()); } else if (g) {
      const r = await send("frame", await new Promise((ok) => canvas.toBlob(ok, "image/jpeg", .8)));
      if (diff(last, g) >= CHANGED) lastNews = now;
      last = g; lastSent = now;
      say(r.paused ? "Paused. The cameras are switched off in Vestibule." : r.last_error ? "Your model isn’t answering. Is Lemonade running?" : quiet(), !!r.last_error);
      if (r.last_summary) noticed.textContent = `${cap(r.last_summary)}.`.replace("..", ".");
    }
  } catch (e) { say(e.message, true); }
  timer = setTimeout(look, Number(store.get("vst_every") || 5) * 1000);
}
const quiet = () => { const m = Math.floor((performance.now() - lastNews) / 60000); return m < 1 ? "Something changed just now" : `Nothing new for ${m === 1 ? "a minute" : m < 60 ? `${m} minutes` : "over an hour"}`; };

// ---------------------------------------------------------------- screens
const status = h("p.camstate", { role: "status" }), darkState = h("p"), noticed = h("p.small"), err = h("p.formerr", { role: "alert" });
const say = (t, bad) => { status.textContent = t; darkState.textContent = bad ? t : "Watching"; for (const x of [status, darkState]) x.classList.toggle("warn", !!bad); };
const name = () => who?.room || cam;

function idle(problem) {
  document.body.className = "plain";
  const every = h("select", { id: "every", onchange: (e) => store.set("vst_every", e.target.value) }, [[2, "Every 2 seconds"], [5, "Every 5 seconds"], [10, "Every 10 seconds"], [30, "Every 30 seconds"]].map(([v, t]) => h("option", { value: v, selected: String(v) === (store.get("vst_every") || "5") }, t)));
  err.textContent = problem || "";
  fill(main, brand(), !cam || !token ? [h("h1", "This phone isn’t a camera yet"), h("p.lead", "In Vestibule, open Settings, then Cameras, and add a phone or tablet. It shows a code. Point this phone’s camera at it.")]
    : [h("h1", who === false ? "This link no longer works" : `Watch the ${name()}`), who === false ? h("p.lead", "A newer link was made for this camera, or it was removed. In Vestibule, open Settings, then Cameras, and connect this phone again.")
      : [h("p.lead", "Stand the phone where it sees most of the room, and plug it in. A picture leaves it only when something changes, and only for your computer at home."), err, h("div.row", h("button.btn.main.big", { onclick: (e) => start(e.currentTarget) }, "Start watching")), h("details.camopts", h("summary", "How often it looks"), h("div.field.pad", h("label", { for: "every" }, "A slower pace saves battery"), every))]]);
}

async function start(btn) {
  btn?.setAttribute("aria-busy", "true"); err.textContent = "";
  try {
    if (!synthetic) {
      if (!navigator.mediaDevices) throw new Error("The camera only works on a secure page. Open the link from Vestibule again: it starts with https.");
      stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment", width: { ideal: 1280 } }, audio: false })
        .catch((e) => { throw new Error(e.name === "NotAllowedError" ? "This browser isn’t allowed to use the camera. Allow it in the page’s settings, then start again." : e.name === "NotFoundError" ? "No camera was found on this device." : `The camera didn’t start (${e.name}). Another app may be using it.`); });
      stream.getVideoTracks()[0].addEventListener("ended", () => { if (on) restart(); });
      video.srcObject = stream; await video.play();
    }
  } catch (e) { idle(e.message); return; }
  on = true; last = null; lastNews = performance.now(); store.set("vst_on", "1"); awake();
  document.body.className = "camon";
  noticed.textContent = "";
  fill(main, synthetic ? view : video, h("div.camfoot", h("div", h("h1", `Watching the ${name()}`), status, noticed), h("button.btn", { onclick: stop }, "Stop")),
    h("button.dark", { "aria-label": "Wake the screen", onclick: wake }, h("div", h("b", cap(name())), darkState, h("span", "Tap to see the picture"))));
  say("Starting"); wake(); look();
}
function stop() { on = false; store.set("vst_on", ""); clearTimeout(timer); clearTimeout(dark); clearInterval(drift); lock?.release?.().catch(() => {}); stream?.getTracks().forEach((t) => t.stop()); stream = null; idle(); }
function restart() { stream?.getTracks().forEach((t) => t.stop()); clearTimeout(timer); start(); }

// The screen: lit for a minute, then dark with a line that moves so it doesn't burn in.
function wake() {
  document.body.classList.remove("isdark"); clearTimeout(dark); clearInterval(drift);
  dark = setTimeout(() => {
    document.body.classList.add("isdark");
    const box = document.querySelector(".dark > div"), move = () => { if (box) box.style.translate = `${Math.round(Math.random() * 60 - 30)}px ${Math.round(Math.random() * 50 - 25)}vh`; };
    move(); drift = setInterval(move, 60000);
  }, DARK_AFTER);
}
async function awake() { try { lock = await navigator.wakeLock?.request("screen"); } catch { /* low battery, or not supported */ } }
// Coming back from another app: the phone has let go of the lock, and sometimes of the camera too.
document.addEventListener("visibilitychange", () => { if (document.visibilityState !== "visible" || !on) return; awake(); if (!synthetic && stream?.getVideoTracks()[0]?.readyState !== "live") restart(); else look(); });

(async () => {
  if (cam && token) {
    const r = await fetch(`/api/cameras/${encodeURIComponent(cam)}/hello`, { headers: { "X-Camera-Token": token } }).catch(() => null);
    who = r?.ok ? await r.json() : r?.status === 401 ? false : null;
  }
  idle();
  // It was watching when the page went away (a restart, a browser update): carry on, if the camera is still allowed.
  const allowed = synthetic || (await navigator.permissions?.query({ name: "camera" }).catch(() => null))?.state === "granted";
  if (who && store.get("vst_on") && allowed) start();
})();
