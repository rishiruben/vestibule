// Rep counting and form checks from pose landmarks. Pure functions, no DOM: the workout page and the
// Node tests run exactly this file.
//
// Input: MediaPipe Pose landmarks (33 points, x/y normalised to the image, visibility 0..1).
// Counting any exercise lives in anyrep.mjs (no list of exercises). The four exercises below add
// detailed form checks when one of them is recognised and both counters agree. Each has the same shape: a joint angle starts high (straight), dips low
// (bent) and comes back. A rep is one full high -> low -> high cycle that clears a minimum range
// of motion. Smoothing, a few stable frames on each threshold and a short cooldown keep pose
// jitter from adding reps.

import { AnyRepCounter } from "./anyrep.mjs";

export const VERSION = "2.0.0";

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

function armTilt(lm, s, aspect) {
  const S = lm[P[s + "Shoulder"]], E = lm[P[s + "Elbow"]];
  return seen(S) && seen(E) ? fromVertical(S, E, aspect) : null;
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
    upperArmL: armTilt(lm, "l", aspect), upperArmR: armTilt(lm, "r", aspect),
    hipSag: null, feetSplit: null,
  };
  // Hip above (+) or below (-) the shoulder-ankle line, in shoulder widths of image height.
  if (seen(S) && seen(H) && seen(A) && A.x !== S.x) {
    const t = (H.x - S.x) / (A.x - S.x), lineY = S.y + t * (A.y - S.y);
    f.hipSag = lineY - H.y;
  }
  const lA = lm[P.lAnkle], rA = lm[P.rAnkle], lS = lm[P.lShoulder], rS = lm[P.rShoulder], lH = lm[P.lHip], rH = lm[P.rHip];
  const hips = [lH, rH].filter(seen);
  if (hips.length) f.hipY = hips.reduce((t, p) => t + p.y, 0) / hips.length;   // image units, larger = lower
  if (seen(lS) && seen(rS) && seen(lH) && seen(rH)) {
    const torso = Math.max(1e-3, Math.hypot(((lS.x + rS.x) - (lH.x + rH.x)) / 2 * aspect, ((lS.y + rS.y) - (lH.y + rH.y)) / 2));
    f.torso = torso;
    // Torso length against shoulder width: about 1.3+ upright facing the camera (more from the side),
    // well under 1 when the body points at the camera (a plank or push-up filmed head-on).
    f.upright = torso / Math.max(1e-3, Math.hypot((lS.x - rS.x) * aspect, lS.y - rS.y));
    f.sideView = Math.abs(lS.x - rS.x) * aspect / torso < 0.35;   // shoulders overlap: filmed from the side
    if (seen(lA) && seen(rA)) {
      // Split stance: one foot ahead of the other. From the side that's horizontal distance; from the
      // front it shows as one ankle lower in the picture (nearer the camera). A wide squat stance
      // from the front is horizontal, so it doesn't count as a split.
      f.split = (f.sideView ? Math.abs(lA.x - rA.x) * aspect : Math.abs(lA.y - rA.y)) / torso;
      f.ankles = { lx: lA.x * aspect, ly: lA.y, rx: rA.x * aspect, ry: rA.y };  // image units; compare against the standing torso
      f.feetSplit = f.split;
    }
  }
  return f;
}

// Joints to highlight in the review for each kind of form problem (landmark indices per side).
const J = (side, ...names) => names.map((n) => P[(side === "left" ? "l" : "r") + n]);

// A squat or lunge keeps the torso fairly upright. Bending over to pick something up isn't a rep:
// from the side the torso tilts past 65 degrees; from the front it looks much shorter than standing.
function upright(rep) {
  const b = rep.bottom;
  if (b.torsoLean != null && b.torsoLean >= 65) return false;
  if (b.torso != null && rep.refTorso && b.torso / rep.refTorso < 0.62) return false;
  return true;
}

// ...and the hips go down. Bending one knee behind you (a standing leg curl) or lifting a knee bends
// the knee just as far, but the hips stay where they were.
function hipsDrop(rep) {
  return rep.hipDrop == null || !rep.refTorso || rep.hipDrop / rep.refTorso >= 0.2;
}
const squatLike = (rep) => upright(rep) && hipsDrop(rep);

export const EXERCISES = {
  squat: {
    label: "Squat", signal: (f) => f.knee, down: 120, up: 158, minRom: 40,
    valid: squatLike,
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
    // Each arm is counted on its own (see EitherArm), so one-arm, alternating and two-arm curls all
    // work, from the side or the front. A curl that never straightens all the way still counts once
    // the arm opens past 120 degrees, and is flagged.
    label: "Bicep curl", signal: (f) => f.elbow, down: 80, up: 120, minRom: 50, perArm: true,
    checks(rep) {
      const out = [], b = rep.bottom, s = rep.side || b.side;
      const tilt = (s === "left" ? b.upperArmL : b.upperArmR) ?? b.upperArm;
      if (rep.min > 60) out.push({ id: "top", say: "Curl all the way up", joints: J(s, "Shoulder", "Elbow", "Wrist"), value: Math.round(rep.min) });
      if (rep.start < 150) out.push({ id: "extend", say: "Straighten your arm fully at the bottom", joints: J(s, "Shoulder", "Elbow", "Wrist"), value: Math.round(rep.start) });
      if (tilt != null && tilt > 35) out.push({ id: "elbow", say: "Keep your elbow at your side", joints: J(s, "Shoulder", "Elbow"), value: Math.round(tilt) });
      if (rep.leanRange != null && rep.leanRange > 15) out.push({ id: "swing", say: "Don't swing your body", joints: J(s, "Shoulder", "Hip"), value: Math.round(rep.leanRange) });
      return out;
    },
  },
  lunge: {
    label: "Lunge", signal: (f) => f.kneeMin, down: 125, up: 158, minRom: 35,
    valid: squatLike,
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
  constructor(exercise, { alpha = 0.45, stable = 3, cooldownMs = 500, signal = null, side = null } = {}) {
    if (!EXERCISES[exercise]) throw new Error(`unknown exercise ${exercise}`);
    this.exercise = exercise; this.ex = EXERCISES[exercise];
    this.signal = signal || this.ex.signal; this.side = side;   // side: count one arm only (EitherArm)
    this.topHip = null;   // hip height while standing, to check the hips go down in a squat or lunge
    this.alpha = alpha; this.stable = stable; this.cooldownMs = cooldownMs;
    this.reps = []; this.state = "unknown"; this.s = null; this.n = 0; this.top = -Infinity; this.cur = null; this.lastRepT = -Infinity;
    this.refTorso = 0;   // torso length while standing, for spotting a forward bend filmed from the front
  }

  /** Feed one frame. Returns { rep, newLow }: rep when one just completed, newLow when this frame is
   *  the deepest point of the rep in progress (the moment worth keeping as a picture). */
  push(t, f) {
    const raw = f && f.ok ? this.signal(f) : null;
    if (raw == null) return { rep: null, newLow: false };
    this.s = this.s == null ? raw : this.alpha * raw + (1 - this.alpha) * this.s;
    const s = this.s, ex = this.ex;
    let newLow = false;
    if (this.state === "unknown" || this.state === "top") {
      if (this.state === "unknown") {
        this.n = s > ex.up ? this.n + 1 : 0;           // start counting only from a straight position
        if (this.n >= this.stable) { this.state = "top"; this.n = 0; this.top = s; this.topHip = null; }
        return { rep: null, newLow: false };
      }
      this.top = Math.max(this.top, s);
      if (f.torso != null) this.refTorso = Math.max(this.refTorso, f.torso);
      if (f.hipY != null) this.topHip = this.topHip == null ? f.hipY : Math.min(this.topHip, f.hipY);   // highest point
      this.n = s < ex.down ? this.n + 1 : 0;
      if (this.n >= this.stable) {
        this.state = "bottom"; this.n = 0;
        this.cur = { start: this.top, startT: t, min: s, bottom: f, bottomT: t, worstLine: f.bodyLine, worstSag: f.hipSag,
                     leanMin: f.torsoLean, leanMax: f.torsoLean, topHip: this.topHip, lowHip: f.hipY ?? null };
        newLow = true;
      }
    } else {
      const c = this.cur;
      if (s < c.min) { c.min = s; c.bottom = f; c.bottomT = t; newLow = true; }
      if (f.bodyLine != null && (c.worstLine == null || f.bodyLine < c.worstLine)) { c.worstLine = f.bodyLine; c.worstSag = f.hipSag; }
      if (f.hipY != null && (c.lowHip == null || f.hipY > c.lowHip)) c.lowHip = f.hipY;
      if (f.torsoLean != null) { c.leanMin = Math.min(c.leanMin ?? f.torsoLean, f.torsoLean); c.leanMax = Math.max(c.leanMax ?? f.torsoLean, f.torsoLean); }
      this.n = s > ex.up ? this.n + 1 : 0;
      if (this.n >= this.stable) {
        this.state = "top"; this.n = 0; this.top = s; this.topHip = null;
        const rom = Math.max(c.start, s) - c.min;
        const hipDrop = c.topHip != null && c.lowHip != null ? c.lowHip - c.topHip : null;
        const candidate = { bottom: c.bottom, refTorso: this.refTorso, hipDrop };
        if (rom >= ex.minRom && t - this.lastRepT >= this.cooldownMs && (!ex.valid || ex.valid(candidate))) {
          this.lastRepT = t;
          const rep = { n: this.reps.length + 1, t, startT: c.startT, bottomT: c.bottomT, start: c.start, min: c.min, end: s, rom,
                        side: this.side, bottom: c.bottom, worstLine: c.worstLine, worstSag: c.worstSag,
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

/** Counts an exercise on each arm separately and merges them: two arms moving together are one rep,
 *  alternating arms are one rep each. */
export class EitherArm {
  constructor(exercise, opts = {}) {
    this.exercise = exercise; this.ex = EXERCISES[exercise]; this.reps = []; this.refTorso = 0;
    this.arms = { left: new RepCounter(exercise, { ...opts, side: "left", signal: (f) => f.elbowL }),
                  right: new RepCounter(exercise, { ...opts, side: "right", signal: (f) => f.elbowR }) };
  }

  push(t, f) {
    const out = { rep: null, newLow: false };
    for (const c of Object.values(this.arms)) {
      const r = c.push(t, f);
      if (r.newLow) out.newLow = true;
      if (!r.rep) continue;
      const last = this.reps[this.reps.length - 1];
      if (last && last.side !== r.rep.side && overlap(last, r.rep) > 0.5) {   // both arms together
        last.flags.push(...r.rep.flags.filter((fl) => !last.flags.some((x) => x.id === fl.id)));
        continue;
      }
      out.rep = { ...r.rep, n: this.reps.length + 1 };
      this.reps.push(out.rep);
    }
    return out;
  }
}

/** Share of the shorter rep's time (bottom threshold to back up) that the two reps have in common. */
function overlap(a, b) {
  const common = Math.min(a.t, b.t) - Math.max(a.startT, b.startT);
  return Math.max(0, common) / Math.max(1, Math.min(a.t - a.startT, b.t - b.startT));
}

/** Decides which exercise is being done from the first seconds of movement. */
export function detectExercise(window) {
  const vals = (k) => window.map((f) => f[k]).filter((v) => v != null);
  const range = (k) => { const v = vals(k); return v.length > 5 ? Math.max(...v) - Math.min(...v) : 0; };
  const median = (k) => { const v = vals(k).sort((a, b) => a - b); return v.length ? v[v.length >> 1] : null; };
  if (window.length < 20) return null;
  const horiz = median("horizontal"), knee = range("kneeMin"), elbow = range("elbow");
  const eitherElbow = Math.max(range("elbowL"), range("elbowR"));   // curls are often one arm at a time
  if (horiz != null && horiz < 35 && elbow > 35) return "pushup";
  if (horiz != null && horiz < 35) return null;
  if (knee > 35) return null;   // squat or lunge: decided from the first real rep (Session.push)
  const up = median("upright");
  if (eitherElbow > 60 && knee < 20 && (up == null || up > 0.8)) return "curl";   // curls are done standing up
  return null;
}

function isLunge(rep, window, ref) {
  if ((rep.bottom.split ?? 0) > 0.35) return true;
  if (!ref) return false;
  const feet = window.filter((f) => f._t >= rep.startT - 1500 && f._t <= rep.t && f.ankles).map((f) => f.ankles);
  if (feet.length < 5) return false;
  const moved = (kx, ky) => Math.max(...feet.map((p) => Math.hypot(p[kx] - feet[0][kx], p[ky] - feet[0][ky]))) / ref;
  return Math.max(moved("lx", "ly"), moved("rx", "ry")) > 0.35;
}

/** One workout set: counting (any exercise), the detailed checks when a known exercise is recognised,
 *  and the summary. */
export class Session {
  constructor({ exercise = "auto", windowMs = 4000 } = {}) {
    this.explicit = exercise !== "auto";           // the person picked one of the known exercises
    this.chosen = this.explicit ? exercise : null;
    this.counters = Object.fromEntries(Object.entries(EXERCISES).map(([k, ex]) => [k, ex.perArm ? new EitherArm(k) : new RepCounter(k)]));
    this.any = new AnyRepCounter();
    this.windowMs = windowMs; this.window = []; this.startedT = null; this.lastT = null; this.frames = 0; this.posed = 0;
    this.shown = 0;
  }
  /** The known exercise, if one was picked, or recognised with a count that agrees with the general counter. */
  get exercise() { return this.usesKnown ? this.chosen : null; }
  get usesKnown() {
    if (this.explicit) return true;
    // During a set the count shown is always the general counter's, so it never flips between two
    // counters. At the end, a recognised exercise whose own count agrees adds its detailed form checks.
    if (!this.chosen || !this.finished) return false;
    return this.counters[this.chosen].reps.length === this.any.count;
  }
  get label() { return this.usesKnown ? EXERCISES[this.chosen].label : this.any.count ? "Exercise" : null; }
  get reps() {
    if (this.usesKnown) return this.counters[this.chosen].reps;
    return this.any.result.reps.map((r) => ({
      n: r.n, t: r.t, bottomT: r.bottom_t, min: null, rom: r.rom,
      flags: r.short ? [{ id: "short", say: "Shorter than your best reps: use the full range", joints: [], value: null }] : [],
    }));
  }

  /** Feed one frame of landmarks (or null when no person was found). */
  push(t, landmarks, aspect = 1) {
    this.frames++; this.lastT = t;
    if (!this.explicit) this.any.push(t, landmarks, aspect);
    const f = landmarks ? features(landmarks, aspect) : { ok: false };
    if (!f.ok) return { features: f, ...this._newRep({ rep: null, newLow: false }) };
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
    if (!this.chosen) {
      // Squat or lunge? Look at the first rep that passed the rep checks (a bend to pick something
      // up doesn't): a lunge has one foot ahead at the bottom, or a foot that stepped during the rep.
      const first = this.counters.lunge.reps[0] || this.counters.squat.reps[0];
      if (first) this.chosen = isLunge(first, this.window, this.counters.lunge.refTorso || this.counters.squat.refTorso) ? "lunge" : "squat";
    }
    return { features: f, ...this._newRep(out) };
  }

  /** A rep event whenever the set's count goes up, whichever counter it comes from. */
  _newRep(out) {
    const reps = this.reps;
    if (this.explicit) return out;
    if (reps.length > this.shown) { this.shown = reps.length; return { rep: reps[reps.length - 1], newLow: out.newLow }; }
    this.shown = reps.length;
    return { rep: null, newLow: out.newLow };
  }

  summary() {
    if (!this.explicit) this.any.flush();
    this.finished = true;
    const reps = this.reps, clean = reps.filter((r) => !r.flags.length).length, known = this.usesKnown;
    const issues = {};
    for (const r of reps) for (const fl of r.flags) (issues[fl.id] ||= { id: fl.id, say: fl.say, reps: [] }).reps.push(r.n);
    return {
      exercise: known ? this.chosen : reps.length ? "other" : null,
      label: known ? EXERCISES[this.chosen].label : reps.length ? "Exercise" : null,
      counter: known ? "known" : "any",
      signal: known ? null : this.any.result.signal ?? null,
      count: reps.length,
      form: reps.length ? Math.round((100 * clean) / reps.length) : null,
      seconds: this.startedT != null ? Math.round((this.lastT - this.startedT) / 100) / 10 : 0,
      pose_coverage: this.frames ? Math.round((1000 * this.posed) / this.frames) / 1000 : 0,
      issues: Object.values(issues),
      reps: reps.map((r) => ({ n: r.n, t: Math.round(r.t), bottom_t: Math.round(r.bottomT), depth: r.min == null ? null : Math.round(r.min),
                               rom: known ? Math.round(r.rom) : Math.round(100 * r.rom) / 100,
                               flags: r.flags.map(({ id, say, joints, value }) => ({ id, say, joints, value })) })),
      version: VERSION,
    };
  }
}
