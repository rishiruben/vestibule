// node --test 'tests/js/*.mjs'
// Synthetic side-view skeletons driven by joint angles, with angle noise, landmark jitter and dropped
// frames, run through the same repcore.mjs the workout page uses.
import test from "node:test";
import assert from "node:assert/strict";
import { angle, features, RepCounter, Session } from "../../vestibule/static/repcore.mjs";

const FPS = 30;
const rad = (d) => (d * Math.PI) / 180;
// theta: direction from straight up, clockwise positive (x right, y down in image space)
const step = (p, len, theta) => ({ x: p.x + len * Math.sin(rad(theta)), y: p.y - len * Math.cos(rad(theta)) });

function rng(seed) { let s = seed; return () => ((s = (s * 1664525 + 1013904223) % 4294967296) / 4294967296); }

function skeleton(parts) {
  const lm = Array.from({ length: 33 }, () => ({ x: 0.5, y: 0.5, z: 0, visibility: 0.2 }));
  const put = (i, p) => { lm[i] = { x: p.x, y: p.y, z: 0, visibility: 0.95 }; };
  for (const [side, o] of [["l", parts.l], ["r", parts.r]]) {
    const base = side === "l" ? 0 : 1;
    put(11 + base, o.shoulder); put(13 + base, o.elbow); put(15 + base, o.wrist);
    put(23 + base, o.hip); put(25 + base, o.knee); put(27 + base, o.ankle);
  }
  return lm;
}

function standingLeg(ankle, knee, shankLean) {
  const k = step(ankle, 0.2, shankLean);
  const h = step(k, 0.2, shankLean - (180 - knee));
  return { ankle, knee: k, hip: h };
}

function squatPose(knee, lean = 20) {
  const shank = (180 - knee) * 0.35;
  const one = (dx) => {
    const leg = standingLeg({ x: 0.45 + dx, y: 0.9 }, knee, shank);
    const shoulder = step(leg.hip, 0.25, lean);
    const elbow = step(shoulder, 0.15, 160), wrist = step(elbow, 0.13, 150);
    return { ...leg, shoulder, elbow, wrist };
  };
  return skeleton({ l: one(0), r: one(0.01) });
}

function lungePose(frontKnee, backKnee, frontLeft) {
  const f = standingLeg({ x: 0.62, y: 0.9 }, frontKnee, (180 - frontKnee) * 0.3);
  const hip = f.hip, lean = 12;
  const bk = step(hip, 0.2, 180 + lean);               // back thigh: down and slightly back
  const ba = step(bk, 0.2, lean - backKnee);           // back shin, bending behind the knee
  const shoulder = step(hip, 0.25, 6), elbow = step(shoulder, 0.15, 175), wrist = step(elbow, 0.13, 175);
  const F = { ...f, shoulder, elbow, wrist }, B = { ankle: ba, knee: bk, hip, shoulder, elbow, wrist };
  return skeleton(frontLeft ? { l: F, r: B } : { l: B, r: F });
}

function pushupPose(elbowAngle, hipDrop = 0) {
  const one = (dx) => {
    const ankle = { x: 0.15 + dx, y: 0.8 };
    const shoulderH = 0.08 + 0.17 * (elbowAngle - 70) / 105;   // straight arms ~0.25 above the floor
    const shoulder = { x: 0.75 + dx, y: 0.8 - shoulderH - 0.02 };
    const hip = { x: (ankle.x + shoulder.x) / 2, y: (ankle.y + shoulder.y) / 2 + hipDrop };
    const knee = { x: (ankle.x + hip.x) / 2, y: (ankle.y + hip.y) / 2 + hipDrop / 2 };
    const wrist = { x: shoulder.x + 0.02, y: 0.8 };
    // place the elbow so shoulder-elbow-wrist makes elbowAngle, bending backwards
    const d = Math.hypot(wrist.x - shoulder.x, wrist.y - shoulder.y), half = d / 2;
    const seg = Math.max(half, half / Math.sin(rad(elbowAngle / 2)));
    const h = Math.sqrt(Math.max(0, seg * seg - half * half));
    const mx = (shoulder.x + wrist.x) / 2, my = (shoulder.y + wrist.y) / 2;
    const ux = (wrist.x - shoulder.x) / d, uy = (wrist.y - shoulder.y) / d;
    const elbow = { x: mx - uy * h * -1, y: my + ux * h * -1 };
    return { ankle, knee, hip, shoulder, elbow, wrist };
  };
  return skeleton({ l: one(0), r: one(0.005) });
}

function curlPose(elbowAngle, upperArm = 2, lean = 2, rightElbow = elbowAngle) {
  const one = (dx, e) => {
    const leg = standingLeg({ x: 0.5 + dx, y: 0.92 }, 176, 1);
    const shoulder = step(leg.hip, 0.27, lean);
    const elbow = step(shoulder, 0.15, 180 - upperArm);
    const wrist = step(elbow, 0.13, 180 - upperArm - (180 - e));
    return { ...leg, shoulder, elbow, wrist };
  };
  return skeleton({ l: one(0, elbowAngle), r: one(0.01, rightElbow) });
}

/** Filmed from the front: shoulders apart, each arm bending in the picture plane. */
function frontCurlPose(left, right) {
  const arm = (sx, sign, e) => {
    const shoulder = { x: sx, y: 0.35 }, elbow = { x: sx + sign * 0.01, y: 0.5 };
    const wrist = step(elbow, 0.13, 180 + sign * (180 - e));   // forearm swings up and in
    return { shoulder, elbow, wrist };
  };
  const leg = (hx) => ({ hip: { x: hx, y: 0.6 }, knee: { x: hx, y: 0.75 }, ankle: { x: hx, y: 0.9 } });
  return skeleton({ l: { ...arm(0.6, 1, left), ...leg(0.56) }, r: { ...arm(0.4, -1, right), ...leg(0.44) } });
}

/** Standing on one leg, the other knee bending behind: hips stay put. */
function legCurlPose(knee) {
  const base = frontCurlPose(170, 170);
  const hip = base[24], k = { x: hip.x, y: hip.y + 0.15 };
  const ankle = step(k, 0.15, 180 - (180 - knee));
  base[26] = { ...k, z: 0, visibility: 0.95 }; base[28] = { ...ankle, z: 0, visibility: 0.95 };
  return base;
}

/** A cycle signal: top for `hold` seconds, smooth dip to `low`, back up. */
function* cycles(n, { top, low, period = 2.2, hold = 0.4, lead = 1.0, tail = 1.0 }) {
  const total = lead + n * (period + hold) + tail;
  for (let i = 0; i < total * FPS; i++) {
    const t = i / FPS;
    let v = top;
    const k = t - lead;
    if (k >= 0 && k < n * (period + hold)) {
      const c = k % (period + hold);
      if (c >= hold) v = top - (top - low) * Math.sin(Math.PI * (c - hold) / period);
    }
    yield { t: t * 1000, v };
  }
}

function jitter(lm, r, amt = 0.004) {
  return lm.map((p) => ({ ...p, x: p.x + (r() - 0.5) * amt, y: p.y + (r() - 0.5) * amt }));
}

function run(gen, poseFn, { exercise = "auto", noise = 3, drop = 0.03, seed = 1 } = {}) {
  const r = rng(seed), s = new Session({ exercise });
  for (const { t, v } of gen) {
    if (r() < drop) { s.push(t, null); continue; }
    s.push(t, jitter(poseFn(v + (r() - 0.5) * 2 * noise, t), r), 1);
  }
  return s.summary();
}

test("angle is measured at the middle point", () => {
  assert.equal(Math.round(angle({ x: 0, y: 0 }, { x: 0, y: 1 }, { x: 1, y: 1 })), 90);
  assert.equal(Math.round(angle({ x: 0, y: 0 }, { x: 0, y: 1 }, { x: 0, y: 2 })), 180);
  assert.equal(Math.round(features(squatPose(90)).knee), 90);
  assert.equal(Math.round(features(curlPose(60)).elbow), 60);
});

test("10 clean squats: detected, counted exactly, no form flags", () => {
  const s = run(cycles(10, { top: 172, low: 85 }), (v) => squatPose(v));
  assert.equal(s.exercise, "squat");
  assert.equal(s.count, 10);
  assert.equal(s.form, 100);
});

test("shallow squats are counted and flagged for depth", () => {
  const s = run(cycles(6, { top: 172, low: 112 }), (v) => squatPose(v), { seed: 2 });
  assert.equal(s.count, 6);
  assert.deepEqual(s.issues.map((i) => i.id), ["depth"]);
  assert.equal(s.form, 0);
});

test("standing still with pose jitter counts nothing", () => {
  const s = run(cycles(0, { top: 168, low: 168, lead: 12, tail: 0 }), (v) => squatPose(v), { exercise: "squat", noise: 8, seed: 3 });
  assert.equal(s.count, 0);
});

test("starting at the bottom doesn't count the half rep", () => {
  const c = new RepCounter("squat");
  let t = 0;
  for (const v of [90, 92, 95, 110, 140, 165, 170, 172, 172, 172]) c.push((t += 33), { ok: true, knee: v });
  assert.equal(c.reps.length, 0);
  for (const v of [150, 120, 100, 90, 90, 90, 110, 140, 165, 170, 172, 172, 172]) c.push((t += 33), { ok: true, knee: v });
  assert.equal(c.reps.length, 1);
});

test("8 push-ups detected; sagging hips are flagged", () => {
  const clean = run(cycles(8, { top: 168, low: 80, period: 1.6 }), (v) => pushupPose(v), { seed: 4 });
  assert.equal(clean.exercise, "pushup");
  assert.equal(clean.count, 8);
  assert.equal(clean.form, 100);
  const sag = run(cycles(8, { top: 168, low: 80, period: 1.6 }), (v) => pushupPose(v, 0.1), { seed: 5 });
  assert.equal(sag.count, 8);
  assert.ok(sag.issues.some((i) => i.id === "hips_sag"));
});

test("6 slow curls detected; swinging elbows forward is flagged", () => {
  const clean = run(cycles(6, { top: 170, low: 40, period: 3.5 }), (v) => curlPose(v), { seed: 6 });
  assert.equal(clean.exercise, "curl");
  assert.equal(clean.count, 6);
  assert.equal(clean.form, 100);
  const drift = run(cycles(6, { top: 170, low: 40, period: 3.5 }), (v) => curlPose(v, 2 + (170 - v) / 130 * 45), { seed: 7 });
  assert.equal(drift.count, 6);
  assert.ok(drift.issues.some((i) => i.id === "elbow"));
});

test("10 alternating lunges are 10 reps", () => {
  let n = 0;
  const gen = cycles(10, { top: 172, low: 92, period: 2.4 });
  const s = run(gen, (v, t) => { n = Math.floor(Math.max(0, t / 1000 - 1.0) / 2.8); return lungePose(v, Math.max(95, v + 5), n % 2 === 0); }, { seed: 8 });
  assert.equal(s.exercise, "lunge");
  assert.equal(s.count, 10);
});

test("no person in frame: nothing detected, coverage reported", () => {
  const s = new Session();
  for (let i = 0; i < 60; i++) s.push(i * 33, null);
  const out = s.summary();
  assert.equal(out.exercise, null);
  assert.equal(out.count, 0);
  assert.equal(out.pose_coverage, 0);
});

test("bending over to pick something up is not a squat rep (filmed from the front)", () => {
  // From the front a forward bend shows as the torso looking much shorter than when standing.
  const c = new RepCounter("squat");
  let t = 0;
  const feed = (knee, torso, n = 1) => { for (let i = 0; i < n; i++) c.push((t += 33), { ok: true, knee, torso, torsoLean: 10 }); };
  feed(175, 0.23, 10);
  for (let k = 175; k >= 75; k -= 5) feed(k, 0.23 - (175 - k) * 0.0011);   // knees bend while the torso folds to ~0.12
  feed(75, 0.12, 5);
  for (let k = 75; k <= 175; k += 5) feed(k, 0.23 - (175 - k) * 0.0011);
  feed(175, 0.23, 10);
  assert.equal(c.reps.length, 0);
  for (let k = 175; k >= 80; k -= 5) feed(k, 0.23 - (175 - k) * 0.0005);   // a real squat: torso only shortens to ~0.18
  feed(80, 0.18, 5);
  for (let k = 80; k <= 175; k += 5) feed(k, 0.23 - (175 - k) * 0.0005);
  feed(175, 0.23, 10);
  assert.equal(c.reps.length, 1);
});

test("front view, one arm curling and the other hand on the hip: every curl counts", () => {
  const s = run(cycles(6, { top: 172, low: 25, period: 3 }), (v) => frontCurlPose(95, v), { seed: 9 });
  assert.equal(s.exercise, "curl");
  assert.equal(s.count, 6);
  assert.equal(s.form, 100);
});

test("alternating curls are one rep per arm; both arms together are one rep", () => {
  const gen = cycles(8, { top: 170, low: 40, period: 2.4 });
  let i = 0;
  const alt = run(gen, (v, t) => {
    i = Math.floor(Math.max(0, t / 1000 - 1.0) / 2.8);
    return i % 2 ? curlPose(170, 2, 2, v) : curlPose(v, 2, 2, 170);
  }, { seed: 10 });
  assert.equal(alt.count, 8);
  const both = run(cycles(6, { top: 170, low: 40, period: 3 }), (v) => curlPose(v, 2, 2, v), { seed: 11 });
  assert.equal(both.count, 6);
});

test("curls that never straighten are counted and flagged", () => {
  const s = run(cycles(5, { top: 132, low: 40, period: 3 }), (v) => curlPose(v), { exercise: "curl", seed: 12 });
  assert.equal(s.count, 5);
  assert.deepEqual(s.issues.map((i) => i.id), ["extend"]);
});

test("a standing leg curl isn't a squat or a lunge, but in auto mode it's counted as an exercise of its own", () => {
  for (const exercise of ["squat", "lunge"]) {
    const s = run(cycles(6, { top: 172, low: 70, period: 2.5 }), (v) => legCurlPose(v), { exercise, seed: 13 });
    assert.equal(s.count, 0, exercise);
  }
  const auto = run(cycles(6, { top: 172, low: 70, period: 2.5 }), (v) => legCurlPose(v), { seed: 13 });
  assert.equal(auto.count, 6);
  assert.equal(auto.exercise, "other");
  assert.equal(auto.counter, "any");
});

/** Seated machine fly from the front: both arms swing out to the sides and back in. */
function flyPose(open) {   // open: 0 (hands together in front) .. 1 (arms wide)
  const arm = (sx, sign) => {
    const shoulder = { x: sx, y: 0.35 };
    const elbow = { x: sx + sign * (0.02 + 0.13 * open), y: 0.42 };
    const wrist = { x: sx + sign * (-0.08 + 0.26 * open), y: 0.36 };
    return { shoulder, elbow, wrist };
  };
  const leg = (hx) => ({ hip: { x: hx, y: 0.62 }, knee: { x: hx + 0.02, y: 0.7 }, ankle: { x: hx + 0.02, y: 0.88 } });
  return skeleton({ l: { ...arm(0.58, 1), ...leg(0.55) }, r: { ...arm(0.42, -1), ...leg(0.45) } });
}

test("an exercise with no rule of its own (a machine fly) is counted from how the body repeats", () => {
  const s = run(cycles(9, { top: 1, low: 0, period: 1.8, hold: 0.3 }), (v) => flyPose(Math.max(0, Math.min(1, v / 1))), { noise: 0.03, seed: 21 });
  assert.equal(s.count, 9);
  assert.equal(s.exercise, "other");
  assert.equal(s.label, "Exercise");   // the local vision model names it after the set
});

test("walking into frame and sitting down before the set doesn't add reps", () => {
  const set = [...cycles(8, { top: 1, low: 0, period: 1.8, hold: 0.3, lead: 0 })];
  const frames = [];
  for (let i = 0; i < 4 * FPS; i++) frames.push({ t: (i * 1000) / FPS, pose: flyPose(0.2 + 0.6 * (i / (4 * FPS))) });   // one slow drift
  for (const { t, v } of set) frames.push({ t: t + 4000, pose: flyPose(v) });
  const r = rng(22), s = new Session();
  for (const f of frames) s.push(f.t, jitter(f.pose, r), 1);
  assert.equal(s.summary().count, 8);
});
