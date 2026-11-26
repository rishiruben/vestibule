// Rep counting and form checks from pose landmarks. Pure functions, no DOM: the workout page and the
// Node tests run exactly this file.
//
// Input: MediaPipe Pose landmarks (33 points, x/y normalised to the image, visibility 0..1).
// Every supported exercise has the same shape: a joint angle starts high (straight), dips low
// (bent) and comes back. A rep is one full high -> low -> high cycle that clears a minimum range
// of motion. Smoothing, a few stable frames on each threshold and a short cooldown keep pose
// jitter from adding reps.

export const VERSION = "1.0.0";

const P = { lShoulder: 11, rShoulder: 12, lElbow: 13, rElbow: 14, lWrist: 15, rWrist: 16,
            lHip: 23, rHip: 24, lKnee: 25, rKnee: 26, lAnkle: 27, rAnkle: 28 };
const VIS = 0.5;

const deg = (r) => (r * 180) / Math.PI;
const seen = (p) => !!p && (p.visibility ?? 1) >= VIS;

/** Angle at b (degrees, 0..180) between b->a and b->c. `aspect` = image width / height. */
export function angle(a, b, c, aspect = 1) {
  const ax = (a.x - b.x) * aspect, ay = a.y - b.y, cx = (c.x - b.x) * aspect, cy = c.y - b.y;
  const n = Math.hypot(ax, ay) * Math.hypot(cx, cy);
  if (!n) return null;
  return deg(Math.acos(Math.max(-1, Math.min(1, (ax * cx + ay * cy) / n))));
}

/** Angle of the line a->b away from vertical (0 = straight up/down, 90 = horizontal). */
function fromVertical(a, b, aspect) {
  const dx = Math.abs((b.x - a.x) * aspect), dy = Math.abs(b.y - a.y);
  return deg(Math.atan2(dx, dy));
}

function sideAngle(lm, s, a, b, c, aspect) {
  const A = lm[P[s + a]], B = lm[P[s + b]], C = lm[P[s + c]];
  return seen(A) && seen(B) && seen(C) ? angle(A, B, C, aspect) : null;
}

function sideScore(lm, s) {
  return ["Shoulder", "Elbow", "Hip", "Knee", "Ankle"].reduce((t, j) => t + (lm[P[s + j]]?.visibility ?? 0), 0);
}

/** Everything the counters and form checks need from one frame. */
export function features(lm, aspect = 1) {
  if (!lm || lm.length < 29) return { ok: false };
  const side = sideScore(lm, "l") >= sideScore(lm, "r") ? "l" : "r";
  const kneeL = sideAngle(lm, "l", "Hip", "Knee", "Ankle", aspect), kneeR = sideAngle(lm, "r", "Hip", "Knee", "Ankle", aspect);
  const elbowL = sideAngle(lm, "l", "Shoulder", "Elbow", "Wrist", aspect), elbowR = sideAngle(lm, "r", "Shoulder", "Elbow", "Wrist", aspect);
  const pick = (l, r) => (side === "l" ? l ?? r : r ?? l);
  const S = lm[P[side + "Shoulder"]], H = lm[P[side + "Hip"]], A = lm[P[side + "Ankle"]], E = lm[P[side + "Elbow"]];
  const f = {
    ok: true, side: side === "l" ? "left" : "right",
    kneeL, kneeR, knee: pick(kneeL, kneeR),
    kneeMin: kneeL != null && kneeR != null ? Math.min(kneeL, kneeR) : pick(kneeL, kneeR),
    kneeGap: kneeL != null && kneeR != null ? Math.abs(kneeL - kneeR) : null,
    elbowL, elbowR, elbow: pick(elbowL, elbowR),
    torsoLean: seen(S) && seen(H) ? fromVertical(H, S, aspect) : null,
    bodyLine: seen(S) && seen(H) && seen(A) ? angle(S, H, A, aspect) : null,
    horizontal: seen(S) && seen(A) ? 90 - fromVertical(S, A, aspect) : null,
    upperArm: seen(S) && seen(E) ? fromVertical(S, E, aspect) : null,
    hipSag: null, feetSplit: null,
  };
  // Hip above (+) or below (-) the shoulder-ankle line, in shoulder widths of image height.
  if (seen(S) && seen(H) && seen(A) && A.x !== S.x) {
    const t = (H.x - S.x) / (A.x - S.x), lineY = S.y + t * (A.y - S.y);
    f.hipSag = lineY - H.y;
  }
  const lA = lm[P.lAnkle], rA = lm[P.rAnkle], lS = lm[P.lShoulder], rS = lm[P.rShoulder], lH = lm[P.lHip], rH = lm[P.rHip];
  if (seen(lA) && seen(rA) && seen(lH) && seen(rH)) {
    const hipW = Math.hypot((lH.x - rH.x) * aspect, lH.y - rH.y) || 1e-3;
    const torso = seen(lS) && seen(rS) ? Math.hypot(((lS.x + rS.x) - (lH.x + rH.x)) / 2 * aspect, ((lS.y + rS.y) - (lH.y + rH.y)) / 2) : hipW * 3;
    f.feetSplit = Math.hypot((lA.x - rA.x) * aspect, lA.y - rA.y) / Math.max(torso, 1e-3);
  }
  return f;
}

// Joints to highlight in the review for each kind of form problem (landmark indices per side).
const J = (side, ...names) => names.map((n) => P[(side === "left" ? "l" : "r") + n]);

export const EXERCISES = {
  squat: {
    label: "Squat", signal: (f) => f.knee, down: 120, up: 158, minRom: 40,
    checks(rep) {
      const out = [], b = rep.bottom;
      if (rep.min > 105) out.push({ id: "depth", say: "Go lower: aim for hips level with your knees", joints: J(b.side, "Hip", "Knee", "Ankle"), value: Math.round(rep.min) });
      if (b.torsoLean != null && b.torsoLean > 50) out.push({ id: "chest", say: "Keep your chest up", joints: J(b.side, "Shoulder", "Hip"), value: Math.round(b.torsoLean) });
      return out;
    },
  },
  pushup: {
    label: "Push-up", signal: (f) => f.elbow, down: 110, up: 150, minRom: 40,
    checks(rep) {
      const out = [], b = rep.bottom;
      if (rep.min > 100) out.push({ id: "depth", say: "Lower your chest further", joints: J(b.side, "Shoulder", "Elbow", "Wrist"), value: Math.round(rep.min) });
      if (rep.worstLine != null && rep.worstLine < 155) {
        const sag = rep.worstSag != null && rep.worstSag < 0;
        out.push({ id: sag ? "hips_sag" : "hips_high", say: sag ? "Hips sagging: tighten your core" : "Hips too high: keep a straight line",
                   joints: J(b.side, "Shoulder", "Hip", "Ankle"), value: Math.round(rep.worstLine) });
      }
      return out;
    },
  },
  curl: {
    label: "Bicep curl", signal: (f) => f.elbow, down: 80, up: 140, minRom: 50,
    checks(rep) {
      const out = [], b = rep.bottom;
      if (rep.min > 60) out.push({ id: "top", say: "Curl all the way up", joints: J(b.side, "Shoulder", "Elbow", "Wrist"), value: Math.round(rep.min) });
      if (rep.start < 150) out.push({ id: "extend", say: "Straighten your arm fully at the bottom", joints: J(b.side, "Shoulder", "Elbow", "Wrist"), value: Math.round(rep.start) });
      if (b.upperArm != null && b.upperArm > 35) out.push({ id: "elbow", say: "Keep your elbow at your side", joints: J(b.side, "Shoulder", "Elbow"), value: Math.round(b.upperArm) });
      if (rep.leanRange != null && rep.leanRange > 15) out.push({ id: "swing", say: "Don't swing your body", joints: J(b.side, "Shoulder", "Hip"), value: Math.round(rep.leanRange) });
      return out;
    },
  },
  lunge: {
    label: "Lunge", signal: (f) => f.kneeMin, down: 125, up: 158, minRom: 35,
    checks(rep) {
      const out = [], b = rep.bottom;
      const bent = b.kneeL != null && b.kneeR != null ? (b.kneeL < b.kneeR ? "left" : "right") : b.side;
      if (rep.min > 110) out.push({ id: "depth", say: "Go lower: back knee toward the floor", joints: J(bent, "Hip", "Knee", "Ankle"), value: Math.round(rep.min) });
      if (b.torsoLean != null && b.torsoLean > 30) out.push({ id: "upright", say: "Keep your torso upright", joints: J(b.side, "Shoulder", "Hip"), value: Math.round(b.torsoLean) });
      return out;
    },
  },
};

/** Counts reps of one exercise from a stream of features. */
export class RepCounter {
  constructor(exercise, { alpha = 0.45, stable = 3, cooldownMs = 500 } = {}) {
    if (!EXERCISES[exercise]) throw new Error(`unknown exercise ${exercise}`);
    this.exercise = exercise; this.ex = EXERCISES[exercise];
    this.alpha = alpha; this.stable = stable; this.cooldownMs = cooldownMs;
    this.reps = []; this.state = "unknown"; this.s = null; this.n = 0; this.top = -Infinity; this.cur = null; this.lastRepT = -Infinity;
  }

  /** Feed one frame. Returns { rep, newLow }: rep when one just completed, newLow when this frame is
   *  the deepest point of the rep in progress (the moment worth keeping as a picture). */
  push(t, f) {
    const raw = f && f.ok ? this.ex.signal(f) : null;
    if (raw == null) return { rep: null, newLow: false };
    this.s = this.s == null ? raw : this.alpha * raw + (1 - this.alpha) * this.s;
    const s = this.s, ex = this.ex;
    let newLow = false;
    if (this.state === "unknown" || this.state === "top") {
      if (this.state === "unknown") {
        this.n = s > ex.up ? this.n + 1 : 0;           // start counting only from a straight position
        if (this.n >= this.stable) { this.state = "top"; this.n = 0; this.top = s; }
        return { rep: null, newLow: false };
      }
      this.top = Math.max(this.top, s);
      this.n = s < ex.down ? this.n + 1 : 0;
      if (this.n >= this.stable) {
        this.state = "bottom"; this.n = 0;
        this.cur = { start: this.top, startT: t, min: s, bottom: f, bottomT: t, worstLine: f.bodyLine, worstSag: f.hipSag,
                     leanMin: f.torsoLean, leanMax: f.torsoLean };
        newLow = true;
      }
    } else {
      const c = this.cur;
      if (s < c.min) { c.min = s; c.bottom = f; c.bottomT = t; newLow = true; }
      if (f.bodyLine != null && (c.worstLine == null || f.bodyLine < c.worstLine)) { c.worstLine = f.bodyLine; c.worstSag = f.hipSag; }
      if (f.torsoLean != null) { c.leanMin = Math.min(c.leanMin ?? f.torsoLean, f.torsoLean); c.leanMax = Math.max(c.leanMax ?? f.torsoLean, f.torsoLean); }
      this.n = s > ex.up ? this.n + 1 : 0;
      if (this.n >= this.stable) {
        this.state = "top"; this.n = 0; this.top = s;
        const rom = Math.max(c.start, s) - c.min;
        if (rom >= ex.minRom && t - this.lastRepT >= this.cooldownMs) {
          this.lastRepT = t;
          const rep = { n: this.reps.length + 1, t, startT: c.startT, bottomT: c.bottomT, start: c.start, min: c.min, end: s, rom,
                        bottom: c.bottom, worstLine: c.worstLine, worstSag: c.worstSag,
                        leanRange: c.leanMin != null ? c.leanMax - c.leanMin : null };
          rep.flags = ex.checks(rep);
          this.reps.push(rep);
          this.cur = null;
          return { rep, newLow: false };
        }
        this.cur = null;
      }
    }
    return { rep: null, newLow };
  }
}

/** Decides which exercise is being done from the first seconds of movement. */
export function detectExercise(window) {
  const vals = (k) => window.map((f) => f[k]).filter((v) => v != null);
  const range = (k) => { const v = vals(k); return v.length > 5 ? Math.max(...v) - Math.min(...v) : 0; };
  const median = (k) => { const v = vals(k).sort((a, b) => a - b); return v.length ? v[v.length >> 1] : null; };
  if (window.length < 20) return null;
  const horiz = median("horizontal"), knee = range("kneeMin"), elbow = range("elbow");
  if (horiz != null && horiz < 35 && elbow > 35) return "pushup";
  if (horiz != null && horiz < 35) return null;
  if (knee > 35) {
    const low = window.filter((f) => f.kneeMin != null && f.kneeMin < 125);
    const gap = low.map((f) => f.kneeGap).filter((v) => v != null).sort((a, b) => a - b);
    const split = low.map((f) => f.feetSplit).filter((v) => v != null).sort((a, b) => a - b);
    const mid = (a) => (a.length ? a[a.length >> 1] : null);
    if ((mid(gap) ?? 0) > 25 || (mid(split) ?? 0) > 1.0) return "lunge";
    return low.length >= 3 ? "squat" : null;
  }
  if (elbow > 60 && knee < 20) return "curl";
  return null;
}

/** One workout set: detection (unless the exercise was chosen), counting and the summary. */
export class Session {
  constructor({ exercise = "auto", windowMs = 4000 } = {}) {
    this.chosen = exercise === "auto" ? null : exercise;
    this.counters = Object.fromEntries(Object.keys(EXERCISES).map((k) => [k, new RepCounter(k)]));
    this.windowMs = windowMs; this.window = []; this.startedT = null; this.lastT = null; this.frames = 0; this.posed = 0;
  }
  get exercise() { return this.chosen; }
  get reps() { return this.chosen ? this.counters[this.chosen].reps : []; }

  /** Feed one frame of landmarks (or null when no person was found). */
  push(t, landmarks, aspect = 1) {
    this.frames++; this.lastT = t;
    const f = landmarks ? features(landmarks, aspect) : { ok: false };
    if (!f.ok) return { features: f, rep: null, newLow: false };
    this.posed++;
    if (this.startedT == null) this.startedT = t;
    if (!this.chosen) {
      f._t = t;
      this.window.push(f);
      while (this.window.length && t - this.window[0]._t > this.windowMs) this.window.shift();
      const pick = detectExercise(this.window);
      if (pick) this.chosen = pick;
    }
    let out = { rep: null, newLow: false };
    for (const [k, c] of Object.entries(this.counters)) {
      const r = c.push(t, f);
      if (k === this.chosen) out = r;
    }
    return { features: f, ...out };
  }

  summary() {
    const reps = this.reps, clean = reps.filter((r) => !r.flags.length).length;
    const issues = {};
    for (const r of reps) for (const fl of r.flags) (issues[fl.id] ||= { id: fl.id, say: fl.say, reps: [] }).reps.push(r.n);
    return {
      exercise: this.chosen, label: this.chosen ? EXERCISES[this.chosen].label : null, count: reps.length,
      form: reps.length ? Math.round((100 * clean) / reps.length) : null,
      seconds: this.startedT != null ? Math.round((this.lastT - this.startedT) / 100) / 10 : 0,
      pose_coverage: this.frames ? Math.round((1000 * this.posed) / this.frames) / 1000 : 0,
      issues: Object.values(issues),
      reps: reps.map((r) => ({ n: r.n, t: Math.round(r.t), bottom_t: Math.round(r.bottomT), depth: Math.round(r.min), rom: Math.round(r.rom),
                               flags: r.flags.map(({ id, say, joints, value }) => ({ id, say, joints, value })) })),
      version: VERSION,
    };
  }
}
