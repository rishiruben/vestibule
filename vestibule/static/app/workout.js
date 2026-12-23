// Count reps with this device's camera. A body is followed on the device itself; when a set ends, only its
// numbers and up to six still pictures go to Vestibule.
import { Session, VERSION } from "/static/repcore.mjs";
import { h, fill, cap, choose, field, list } from "./lib.js";
import { brand } from "./brand.js";
import { reps } from "./reps.js";

const main = document.getElementById("main"), params = new URLSearchParams(location.search);
const clip = params.get("video"), keepClip = params.has("save"), asLive = !clip || params.has("live");      // test mode: a recorded clip instead of the camera
const trace = params.has("trace") ? (window.benchTrace = []) : null;
const r1 = (v) => (v == null ? null : Math.round(v)), r2 = (v) => (v == null ? null : Math.round(v * 100) / 100);
const store = { get(k) { try { return localStorage.getItem(k); } catch { return null; } }, set(k, v) { try { localStorage.setItem(k, v); } catch { /* private window */ } } };
// A phone that's only a camera brings its link along (#cam=<id>&token=<token>). A signed-in phone needs none.
const link = new URLSearchParams(location.hash.slice(1));
if (link.get("cam") && link.get("token")) { store.set("vst_cam", link.get("cam")); store.set("vst_token", link.get("token")); history.replaceState(null, "", location.pathname + location.search); }
const cam = store.get("vst_cam"), token = store.get("vst_token");
let resident = false;

const BONES = [[11, 12], [11, 13], [13, 15], [12, 14], [14, 16], [11, 23], [12, 24], [23, 24], [23, 25], [25, 27], [24, 26], [26, 28]], JOINTS = [11, 12, 13, 14, 15, 16, 23, 24, 25, 26, 27, 28];
const AUTO_END = 10000, MOST_FLAGGED = 5, COUNTDOWN = 5;
const NEEDS = {   // what each exercise needs to see (either side)
  squat: [[23, 25, 27], [24, 26, 28]], lunge: [[23, 25, 27], [24, 26, 28]], pushup: [[11, 13, 15, 23, 27], [12, 14, 16, 24, 28]], curl: [[11, 13, 15], [12, 14, 16]], auto: [[11, 23, 25, 27], [12, 24, 26, 28]] };

// ---------------------------------------------------------------- the page
const exercise = choose([["auto", "Work it out for me"], ["squat", "Squats"], ["pushup", "Push-ups"], ["curl", "Bicep curls"], ["lunge", "Lunges"]], params.get("exercise") || "auto", { onchange: () => { if (running) fresh(); } });
const facing = choose([["user", "Front, facing you"], ["environment", "Back"]], store.get("vst_facing") || "user", { onchange: (e) => store.set("vst_facing", e.target.value) });
const voice = h("input", { type: "checkbox", onchange: (e) => store.set("vst_voice", e.target.checked ? "1" : "0") }), voiceRow = h("label.pick", voice, h("span", "Say the count out loud"));
const status = h("p.formerr", { role: "alert" }), startBtn = h("button.btn.main.big", { onclick: () => start() }, "Start"), result = h("div.result", { "aria-live": "polite" });
const canvas = h("canvas", { width: 960, height: 720, "aria-label": "What the camera sees, with your body drawn over it" }), count = h("b.reps-now", "0"), what = h("span"), cueEl = h("p.cue");
const stage = h("div.stage", { hidden: true }, canvas, cueEl, h("div.stagefoot", h("div", { "aria-live": "polite" }, count, what), h("div.row", h("button.btn", { onclick: () => endSet() }, "End the set"), h("button.btn", { onclick: stop }, "Stop"))));
fill(main, brand("/"), h("h1", "Count my reps"), result, h("p.lead", "Stand two or three metres away with your whole body in view, side-on for squats, push-ups and lunges. It counts down from five, and a set ends by itself when you rest."),
  h("div.stack", h("div.two", field("Exercise", exercise), field("Camera", facing)), voiceRow, status, h("div.row", startBtn, h("a.btn.big", { href: "/#/workouts", hidden: true }, "All workouts"))),
  h("p.small.dim.keep", "Your body is followed on this device, and the video never leaves it. When a set ends, its numbers and up to six still pictures go to Vestibule at home, where only you can see them."), stage);

// Spoken counts only use voices that run on this device: some browsers' own voices send the text to an online service.
const voices = () => (window.speechSynthesis?.getVoices() || []).filter((v) => v.localService);
const voiceSetup = () => { const ok = voices().length > 0; voice.disabled = !ok; voice.checked = ok && store.get("vst_voice") !== "0"; voiceRow.hidden = !ok; };
voiceSetup();
window.speechSynthesis?.addEventListener?.("voiceschanged", voiceSetup);
function say(text) {
  if (!voice.checked || !asLive) return;
  const v = voices(), u = new SpeechSynthesisUtterance(text);
  u.voice = v.find((x) => x.lang.startsWith((navigator.language || "en").slice(0, 2))) || v[0];
  u.rate = 1.1; speechSynthesis.cancel(); speechSynthesis.speak(u);
}
const cue = (text, kind = "") => { cueEl.textContent = text; cueEl.className = `cue ${kind}`; };

// ---------------------------------------------------------------- following a body
let pose = null, video = null, stream = null, session = null, running = false, lastT = -1, lastRepT = 0, countdownUntil = 0, seenT = 0, hinting = false;
let mirror = false, flash = { joints: [], until: 0 }, kept = [], keptGood = false, recent = [], lock;
const snap = h("canvas");

async function loadPose() {
  if (pose) return pose;
  const { FilesetResolver, PoseLandmarker } = await import("/static/vendor/vision_bundle.mjs").catch(() => { throw new Error("The part that follows your body isn’t downloaded yet. Get it in Vestibule, under Workouts."); });
  const files = await FilesetResolver.forVisionTasks("/static/vendor/wasm");
  const opts = (delegate) => ({ baseOptions: { modelAssetPath: "/static/vendor/pose_landmarker_full.task", delegate }, runningMode: "VIDEO", numPoses: 1, minPoseDetectionConfidence: .5, minPosePresenceConfidence: .5, minTrackingConfidence: .5 });
  try { pose = await PoseLandmarker.createFromOptions(files, opts("GPU")); } catch { pose = await PoseLandmarker.createFromOptions(files, opts("CPU")); }
  return pose;
}
function fresh() {
  session = new Session({ exercise: exercise.value });
  kept = []; keptGood = false; lastRepT = 0; recent = []; hinting = false;
  count.textContent = "0"; what.textContent = session.label || "Counting"; cue("");
}
const word = (s, n) => (s.label === "Exercise" ? "rep" : s.label.toLowerCase()) + (n === 1 ? "" : "s");

// Before the first rep: what the camera can't see yet.
function framing(lm, t) {
  if (session.reps.length) { if (hinting) { cue(""); hinting = false; } return; }
  const vis = (i) => lm && (lm[i].visibility ?? 1) >= .5, need = NEEDS[session.exercise || exercise.value] || NEEDS.auto;
  const text = !lm ? (t - seenT > 1500 ? "Step into view" : null) : need.some((side) => side.every(vis)) ? "Ready when you are"
    : ![27, 28].some(vis) && need.flat().some((i) => i >= 25) ? "Step back until your feet are in view" : ![15, 16].some(vis) ? "Keep your arms in view" : "Turn until your whole side is in view";
  if (text && cueEl.textContent !== text) cue(text);
  hinting = !!text;
}
function draw(lm) {
  const g = canvas.getContext("2d"), w = video.videoWidth, h2 = video.videoHeight;
  if (canvas.width !== w || canvas.height !== h2) { canvas.width = w; canvas.height = h2; }
  g.save();
  if (mirror) { g.translate(w, 0); g.scale(-1, 1); }
  g.drawImage(video, 0, 0, w, h2);
  if (lm) {
    const hot = new Set(performance.now() < flash.until ? flash.joints : []);
    g.lineWidth = Math.max(3, w / 200); g.lineCap = "round";
    for (const [a, b] of BONES) { const A = lm[a], B = lm[b]; if ((A.visibility ?? 1) < .5 || (B.visibility ?? 1) < .5) continue; g.strokeStyle = hot.has(a) && hot.has(b) ? "#ff5a48" : "rgba(255,255,255,.9)"; g.beginPath(); g.moveTo(A.x * w, A.y * h2); g.lineTo(B.x * w, B.y * h2); g.stroke(); }
    for (const i of JOINTS) { const p = lm[i]; if ((p.visibility ?? 1) < .5) continue; g.fillStyle = hot.has(i) ? "#ff5a48" : "#fff"; g.beginPath(); g.arc(p.x * w, p.y * h2, Math.max(4, w / 140), 0, Math.PI * 2); g.fill(); }
  }
  g.restore();
}
function keepFrame(rep) {
  const bad = rep.flags.length > 0;
  if (!snap.width || (bad ? kept.filter((k) => k.kind === "flag").length >= MOST_FLAGGED : keptGood)) return;
  kept.push({ rep: rep.n, kind: bad ? "flag" : "good", jpeg: snap.toDataURL("image/jpeg", .8), landmarks: snap._lm });
  if (!bad) keptGood = true;
}
const small = (lm) => lm.map((p) => ({ x: p.x, y: p.y, visibility: p.visibility ?? 1 }));
const fit = () => Math.min(1, 640 / Math.max(video.videoWidth, video.videoHeight));

function onFrame() {
  if (!running) return;
  const t = clip ? video.currentTime * 1000 : performance.now();
  if (countdownUntil) {                         // get into position: show the camera, count nothing
    const left = Math.ceil((countdownUntil - performance.now()) / 1000);
    if (video.readyState >= 2) draw(null);
    if (left > 0) { if (cueEl.textContent !== String(left)) { cue(String(left), "big"); if (left <= 3) say(String(left)); } } else { countdownUntil = 0; cue(""); say("Go"); }
    requestAnimationFrame(onFrame); return;
  }
  if (video.readyState >= 2 && video.currentTime !== lastT) {
    lastT = video.currentTime;
    const res = pose.detectForVideo(video, t), lm = res.landmarks?.[0] || null, out = session.push(t, lm, video.videoWidth / video.videoHeight);
    if (trace) {
      const f = out.features, row = { t: Math.round(t), ex: session.exercise, rep: out.rep ? out.rep.n : null };
      if (f.ok) for (const [k, v] of Object.entries(f)) if (typeof v === "number") row[k] = Math.abs(v) < 5 ? r2(v) : r1(v); else if (typeof v === "boolean") row[k] = v;
      if (lm) { row.lm = lm.map((p) => [Math.round(p.x * 1000) / 1000, Math.round(p.y * 1000) / 1000, r2(p.visibility ?? 1)]); row.aspect = r2(video.videoWidth / video.videoHeight); }
      trace.push(row);
    }
    draw(lm);
    if (lm) seenT = t;
    if (asLive) framing(lm, t);
    if (out.newLow && lm) {                       // the deepest point so far of this rep: worth a picture
      snap.width = Math.round(video.videoWidth * fit()); snap.height = Math.round(video.videoHeight * fit());
      snap.getContext("2d").drawImage(video, 0, 0, snap.width, snap.height); snap._lm = small(lm);
    }
    what.textContent = !session.label ? "Counting" : session.label === "Exercise" ? "reps" : session.label;
    if (!session.explicit) count.textContent = String(session.reps.length);   // follows the latest recount, down as well as up
    if (lm && !session.exercise && t - (recent.at(-1)?.t ?? -1e9) >= 200) {   // the last six seconds, small, five a second
      const c = recent.length >= 30 ? recent.shift().c : h("canvas");
      c.width = Math.round(video.videoWidth * fit()); c.height = Math.round(video.videoHeight * fit());
      c.getContext("2d").drawImage(video, 0, 0, c.width, c.height);
      recent.push({ t, c, lm: small(lm) });
    }
    if (out.rep && !session.exercise && recent.length) {
      // Any exercise: a rep's picture is both of its ends side by side, so the model at home sees the movement
      // (which end is rest can't always be told from the pose alone).
      const near = (when) => recent.reduce((a, b) => (Math.abs(b.t - when) < Math.abs(a.t - when) ? b : a)), far = near(out.rep.bottomT);
      const apart = (p, q) => JOINTS.reduce((s, k) => s + Math.abs(p[k].x - q[k].x) + Math.abs(p[k].y - q[k].y), 0), rest = recent.reduce((a, b) => (apart(b.lm, far.lm) > apart(a.lm, far.lm) ? b : a));
      snap.width = far.c.width + rest.c.width; snap.height = Math.max(far.c.height, rest.c.height);
      const g = snap.getContext("2d"); g.drawImage(far.c, 0, 0); g.drawImage(rest.c, far.c.width, 0); snap._lm = far.lm;
    }
    if (out.rep) {
      lastRepT = t; count.textContent = String(session.reps.length);
      const f = out.rep.flags[0];
      cue(f ? f.say : "Good", f ? "bad" : ""); hinting = false;
      say(f ? `${session.reps.length}. ${f.say.split(":")[0]}` : String(session.reps.length));
      if (f) flash = { joints: f.joints, until: performance.now() + 1500 };
      keepFrame(out.rep);
    }
    if (!clip && session.reps.length && t - lastRepT > AUTO_END) endSet();
  }
  if (clip && video.ended) {
    running = false;
    const s = session.summary();
    window.benchResult = { ...s, frames: kept.length, version: VERSION }; document.title = "done";
    endSet(); return;
  }
  requestAnimationFrame(onFrame);
}

// ---------------------------------------------------------------- a set
async function endSet() {
  const s = session.summary(), frames = kept;
  fresh();
  if (!s.count) { cue("No reps counted yet"); return; }
  show(s);
  say(`Set done. ${s.count} ${word(s, s.count)}.`);
  cue(`${s.count} ${word(s, s.count)}. Go again when you like`);
  if (clip && !keepClip) return;
  try {
    const headers = { "Content-Type": "application/json" };
    if (cam && token) { headers["X-Camera-Id"] = cam; if (!resident) headers["X-Camera-Token"] = token; }
    const r = await fetch("/api/workouts", { method: "POST", headers, body: JSON.stringify({ summary: s, frames }) }), d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(r.status === 401 ? "this phone isn’t signed in" : d.error || `error ${r.status}`);
    if (resident) coach(d.id, s); else show(s, null, "Saved. The coaching appears in Vestibule, under Workouts.");
  } catch (e) { show(s, null, `This set wasn’t saved: ${e.message}.`, true); cue("This set wasn’t saved", "bad"); }
}
async function coach(id, s) {
  show(s, null, "Saved. Your model is looking at it…");
  for (let i = 0; i < 90; i++) {
    await new Promise((r) => setTimeout(r, 2000));
    const x = await fetch(`/api/workouts/${id}`).then((r) => r.json()).catch(() => null);
    if (x?.status === "done") { show(s, x.coach, "Saved."); return; }
  }
  show(s, null, "Saved. The coaching appears under Workouts when your model gets to it.");
}
function show(s, words, note, bad) {
  fill(result, h("div.wset", h("div", h("h2", `${s.count} ${word(s, s.count)}`), h("p.small.dim", s.form === 100 ? "Every rep looked good." : `${s.reps.filter((r) => !r.flags.length).length} of ${s.count} without a problem.`)), reps(s)),
    s.issues.length ? h("ul.plain.small", s.issues.map((i) => h("li", `${cap(i.say)} (${i.reps.length > 1 ? "reps" : "rep"} ${list(i.reps.map(String))}).`))) : null, words ? h("p", words) : null, note ? h("p.small", { class: bad ? "bad" : "dim" }, note) : null);
}

async function start() {
  startBtn.setAttribute("aria-busy", "true"); status.textContent = "";
  try {
    if (!clip && !navigator.mediaDevices) throw new Error("The camera only works on a secure page. On a phone, open Vestibule with the link from Settings, Phones and laptops.");
    await loadPose();
    video = h("video"); video.playsInline = true; video.muted = true;
    if (clip) { video.src = clip; video.playbackRate = Number(params.get("rate") || 1); mirror = false; await video.play(); } else {
      stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: facing.value, width: { ideal: 1280 }, height: { ideal: 720 } }, audio: false })
        .catch((e) => { throw new Error(e.name === "NotAllowedError" ? "This browser isn’t allowed to use the camera. Allow it in the page’s settings, then start again." : e.name === "NotFoundError" ? "No camera was found on this device." : `The camera didn’t start (${e.name}). Another app may be using it.`); });
      video.srcObject = stream; await video.play(); mirror = facing.value === "user";
      awake();
    }
    stage.hidden = false; document.body.classList.add("filming");
    running = true; fresh(); lastT = -1; seenT = performance.now();
    countdownUntil = asLive ? performance.now() + COUNTDOWN * 1000 : 0;
    requestAnimationFrame(onFrame);
  } catch (e) { status.textContent = e.message || String(e); } finally { startBtn.removeAttribute("aria-busy"); }
}
function stop() {
  if (session?.reps.length) endSet();
  running = false; stream?.getTracks().forEach((t) => t.stop()); stream = null; lock?.release?.().catch(() => {});
  stage.hidden = true; document.body.classList.remove("filming"); scrollTo(0, 0);
}
async function awake() { try { lock = await navigator.wakeLock?.request("screen"); } catch { /* not supported */ } }
document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible" && running && !clip) awake(); });

fetch("/api/state").then((r) => {
  resident = r.ok;
  document.querySelector('a[href="/#/workouts"]').hidden = !resident;
  if (!resident && !(cam && token) && !clip) { startBtn.disabled = true; status.textContent = "This phone isn’t signed in, so a set couldn’t be saved. In Vestibule on your computer, open Settings, then Phones and laptops, and add it."; }
}).catch(() => { status.textContent = "Vestibule isn’t answering. Is this device on your home network?"; });
if (clip && params.has("autostart")) start();
