// Rep counting for any exercise, with no list of exercises.
//
// Every exercise is a movement that repeats. So instead of a rule per exercise, this looks at about
// twenty body-relative signals from the pose (joint angles, hands and feet relative to the torso,
// how far apart the hands are), finds the one that repeats most clearly, and counts its cycles.
// A push-up from the front, a pec deck, a leg extension or something it has never seen all work the
// same way. What the exercise is called comes from the local vision model, not from here.
//
// Pure functions, no DOM: the workout page and the Node tests run exactly this file.

export const VIS = { v: 0.5, pos: 0.5 };   // landmark confidence needed for angles and for positions
const HZ = 15;                 // signals are resampled to this rate
const MIN_PERIOD = 0.6;        // seconds: faster than this is jitter, not reps
const MAX_PERIOD = 7;          // seconds: slower than this isn't a rep we can see repeating
// Tuned on recorded sets from a home gym and public clips (see eval/RESULTS.md).
export const TUNE = { active: 0.4, drift: 0.6, pad: 0.5, twitch: 0.4, lo: 0.35, hi: 0.65 };
const L = { nose: 0, lSh: 11, rSh: 12, lEl: 13, rEl: 14, lWr: 15, rWr: 16, lHip: 23, rHip: 24, lKn: 25, rKn: 26, lAn: 27, rAn: 28 };

const ok = (p, min = VIS.v) => !!p && (p[2] ?? p.visibility ?? 1) >= min;
const X = (p) => p[0] ?? p.x, Y = (p) => p[1] ?? p.y;

function ang(a, b, c, k) {
  const ax = (X(a) - X(b)) * k, ay = Y(a) - Y(b), cx = (X(c) - X(b)) * k, cy = Y(c) - Y(b);
  const n = Math.hypot(ax, ay) * Math.hypot(cx, cy);
  return n ? (Math.acos(Math.max(-1, Math.min(1, (ax * cx + ay * cy) / n))) * 180) / Math.PI : null;
}

/** Body-relative signals for one frame of landmarks ([x, y, visibility] or {x, y, visibility}).
 *  Angles in degrees; positions in torso lengths, so the distance from the camera doesn't matter. */
export function signals(lm, aspect = 1) {
  if (!lm || lm.length < 29) return null;
  const p = (i) => (ok(lm[i]) ? lm[i] : null);
  const q = (i) => (ok(lm[i], VIS.pos) ? lm[i] : null);   // for positions
  const k = aspect;
  const sh = [p(L.lSh), p(L.rSh)].filter(Boolean), hp = [p(L.lHip), p(L.rHip)].filter(Boolean);
  if (!sh.length) return null;
  const mid = (a) => [a.reduce((t, q) => t + X(q), 0) / a.length, a.reduce((t, q) => t + Y(q), 0) / a.length];
  const S = mid(sh), H = hp.length ? mid(hp) : null;
  let scale = H ? Math.hypot((S[0] - H[0]) * k, S[1] - H[1]) : 0;
  if (sh.length === 2) scale = Math.max(scale, 1.3 * Math.hypot((X(sh[0]) - X(sh[1])) * k, Y(sh[0]) - Y(sh[1])));
  if (scale < 1e-3) return null;
  const rel = (q, o) => (q && o ? [((X(q) - o[0]) * k) / scale, (Y(q) - o[1]) / scale] : [null, null]);
  const out = {};
  const A = (name, a, b, c) => { out[name] = a && b && c ? ang(a, b, c, k) : null; };
  for (const s of ["l", "r"]) {
    const sh_ = p(L[s + "Sh"]), el = p(L[s + "El"]), wr = p(L[s + "Wr"]), hi = p(L[s + "Hip"]), kn = p(L[s + "Kn"]), an = p(L[s + "An"]);
    A(s + "Elbow", sh_, el, wr); A(s + "Knee", hi, kn, an); A(s + "Shoulder", hi, sh_, el); A(s + "Hip", sh_, hi, kn);
    [out[s + "WristX"], out[s + "WristY"]] = rel(q(L[s + "Wr"]), S);
    [out[s + "ElbowX"], out[s + "ElbowY"]] = rel(q(L[s + "El"]), S);
    [out[s + "AnkleX"], out[s + "AnkleY"]] = rel(q(L[s + "An"]), H);
    [, out[s + "KneeY"]] = rel(q(L[s + "Kn"]), H);
  }
  const lw = q(L.lWr), rw = q(L.rWr), le = q(L.lEl), re = q(L.rEl), la = q(L.lAn), ra = q(L.rAn);
  out.handSpread = lw && rw ? (Math.abs(X(lw) - X(rw)) * k) / scale : null;
  out.elbowSpread = le && re ? (Math.abs(X(le) - X(re)) * k) / scale : null;
  out.footSpread = la && ra ? (Math.abs(X(la) - X(ra)) * k) / scale : null;
  // The body against its supports: shoulders vs hands (push-ups from any side), hips vs feet (squats).
  const wr2 = [lw, rw].filter(Boolean), an2 = [la, ra].filter(Boolean);
  out.bodyOverHands = wr2.length ? (mid(wr2)[1] - S[1]) / scale : null;
  out.hipsOverFeet = H && an2.length ? (mid(an2)[1] - H[1]) / scale : null;
  out.headY = p(L.nose) && H ? (Y(p(L.nose)) - H[1]) / scale : null;
  return out;
}

const isAngle = (name) => /Elbow$|Knee$|Shoulder$|Hip$/.test(name);
const minAmp = (name) => (isAngle(name) ? 25 : 0.18);   // degrees, or torso lengths

/** Resample one signal from [t ms, value|null] pairs onto a HZ grid; short gaps are filled, long ones stay null. */
function resample(pts, t0, n) {
  const out = new Array(n).fill(null);
  let j = 0;
  for (let i = 0; i < n; i++) {
    const t = t0 + (i * 1000) / HZ;
    while (j + 1 < pts.length && pts[j + 1][0] <= t) j++;
    const a = pts[j], b = pts[j + 1];
    if (!a) continue;
    if (b && a[0] <= t && b[0] - a[0] < 600) out[i] = a[1] + ((b[1] - a[1]) * (t - a[0])) / Math.max(1, b[0] - a[0]);
    else if (Math.abs(a[0] - t) < 150) out[i] = a[1];
  }
  return out;
}

function smooth(v, w = 2) {
  return v.map((x, i) => {
    if (x == null) return null;
    let s = 0, c = 0;
    for (let k = i - w; k <= i + w; k++) if (v[k] != null) { s += v[k]; c++; }
    return s / c;
  });
}

function quantile(v, q) {
  const a = v.filter((x) => x != null).sort((x, y) => x - y);
  return a.length ? a[Math.min(a.length - 1, Math.max(0, Math.round(q * (a.length - 1))))] : null;
}

/** How strongly a signal repeats: autocorrelation at a rep-like lag (0..1), and that lag. The first
 *  strong peak wins over a later, slightly higher one: two or three reps also line up, and the count
 *  needs the length of one. */
function periodicity(v) {
  const vals = v.filter((x) => x != null);
  if (vals.length < HZ * 3) return { r: 0, lag: 0 };
  const mean = vals.reduce((a, b) => a + b, 0) / vals.length;
  const d = v.map((x) => (x == null ? null : x - mean));
  const rs = [];
  for (let lag = 1; lag <= Math.round(MAX_PERIOD * HZ) && lag < d.length / 2; lag++) {
    let num = 0, da = 0, db = 0, n = 0;
    for (let i = 0; i + lag < d.length; i++) {
      const a = d[i], b = d[i + lag];
      if (a == null || b == null) continue;
      num += a * b; da += a * a; db += b * b; n++;
    }
    rs[lag] = n >= HZ * 2 && da && db ? num / Math.sqrt(da * db) : null;
  }
  const lo = Math.round(MIN_PERIOD * HZ);
  const peaks = [];
  for (let lag = Math.max(lo, 2); lag < rs.length - 1; lag++) {
    const r = rs[lag];
    if (r != null && r > 0 && r >= (rs[lag - 1] ?? -1) && r >= (rs[lag + 1] ?? -1)) peaks.push({ r, lag });
  }
  if (!peaks.length) return { r: 0, lag: 0 };
  const top = Math.max(...peaks.map((q) => q.r));
  return peaks.find((q) => q.r >= 0.8 * top);
}

/** Cycles of a signal: each one leaves the resting side, crosses to the far side and comes back. */
function cycles(v, lo, hi, restHigh) {
  const out = [];
  let state = null, start = null, far = null, extreme = null;
  for (let i = 0; i < v.length; i++) {
    const x = v[i];
    if (x == null) continue;
    const side = x >= hi ? "high" : x <= lo ? "low" : null;
    if (!side) continue;
    const rest = restHigh ? "high" : "low";
    if (state == null) { state = side; if (side !== rest) { start = i; far = i; extreme = x; } continue; }
    if (state === rest && side !== rest) { state = side; start = start ?? i; far = i; extreme = x; }
    else if (state !== rest && side !== rest) {
      if (restHigh ? x < extreme : x > extreme) { extreme = x; far = i; }
    } else if (state !== rest && side === rest) {
      state = rest;
      if (start != null) out.push({ start, far, end: i, extreme });
      start = null;
    }
    if (state === rest && side === rest) start = null;
  }
  return out;
}

/** Cycles of one signal within the stretch where it repeats at `lag` (in samples). */
function setCycles(v, lag, n) {
  // Only the stretch that repeats is the set: around each moment, does the signal match itself one
  // rep later? Walking up, sitting down and getting off the machine don't.
  const half = Math.max(Math.round(1.5 * lag), Math.round(1.5 * HZ));
  const corrAt = (i, L) => {   // correlation of the signal with itself L samples later, in a window around i
    const xs = [], ys = [];
    for (let k = Math.max(0, i - half); k + L < Math.min(n, i + half); k++) {
      if (v[k] != null && v[k + L] != null) { xs.push(v[k]); ys.push(v[k + L]); }
    }
    if (xs.length < L) return 0;
    const mx = xs.reduce((a, b) => a + b, 0) / xs.length, my = ys.reduce((a, b) => a + b, 0) / ys.length;
    let num = 0, da = 0, db = 0;
    for (let k = 0; k < xs.length; k++) { num += (xs[k] - mx) * (ys[k] - my); da += (xs[k] - mx) ** 2; db += (ys[k] - my) ** 2; }
    return da && db ? num / Math.sqrt(da * db) : 0;
  };
  // People slow down as they tire: allow the rep length to drift from the set's typical one.
  const lags = [];
  for (let L = Math.max(2, Math.round(lag * 0.75)); L <= Math.round(lag * 1.5); L += Math.max(1, Math.round(lag / 12))) lags.push(L);
  // Part of the set: repeats at the set's own tempo, or very clearly at a drifted one.
  const inSet = (i) => corrAt(i, lag) >= TUNE.active || Math.max(...lags.map((L) => corrAt(i, L))) >= TUNE.drift;
  const act = v.map((x, i) => x != null && inSet(i));
  for (let i = 0, last = -1e9; i < n; i++) {   // rep-sized holes (a slow rep, a pause) still belong to the set
    if (act[i]) { if (i - last > 1 && i - last <= lag * 1.5) for (let k = last + 1; k < i; k++) act[k] = true; last = i; }
  }
  const first = act.indexOf(true), lastA = act.lastIndexOf(true);
  if (first < 0) return [];
  const pad = Math.round(lag * TUNE.pad);
  const seg = v.map((x, i) => (i >= first - pad && i <= lastA + pad ? x : null));
  const p10 = quantile(seg, 0.1), p90 = quantile(seg, 0.9);
  const lo = p10 + TUNE.lo * (p90 - p10), hi = p10 + TUNE.hi * (p90 - p10);
  // The resting side is where the signal sits most of the time.
  const restHigh = seg.filter((x) => x != null && x >= hi).length >= seg.filter((x) => x != null && x <= lo).length;
  const rest = restHigh ? p90 : p10;
  let cs = cycles(seg, lo, hi, restHigh).filter((c) => (c.end - c.start) / HZ <= MAX_PERIOD);
  // A cycle much smaller than the others is a twitch, not a rep.
  const med = quantile(cs.map((c) => Math.abs(c.extreme - rest)), 0.5) ?? 0;
  return cs.filter((c) => Math.abs(c.extreme - rest) >= TUNE.twitch * med).map((c) => ({ ...c, rom: Math.abs(c.extreme - rest) }));
}

/** Left and right moving in turn (alternating curls or lunges): the matching left/right pair, or null. */
function alternating(cands) {
  const by = Object.fromEntries(cands.map((c) => [c.name, c]));
  let best = null;
  for (const [l, r] of [["lElbow", "rElbow"], ["lKnee", "rKnee"], ["lShoulder", "rShoulder"], ["lHip", "rHip"],
                        ["lWristY", "rWristY"], ["lAnkleY", "rAnkleY"], ["lKneeY", "rKneeY"]]) {
    const a = by[l], b = by[r];
    if (!a || !b || a.r < 0.35 || b.r < 0.35 || Math.abs(a.lag - b.lag) > 0.2 * Math.max(a.lag, b.lag)) continue;
    let num = 0, da = 0, db = 0;
    const ma = quantile(a.v, 0.5), mb = quantile(b.v, 0.5);
    for (let i = 0; i < a.v.length; i++) {
      if (a.v[i] == null || b.v[i] == null) continue;
      num += (a.v[i] - ma) * (b.v[i] - mb); da += (a.v[i] - ma) ** 2; db += (b.v[i] - mb) ** 2;
    }
    const corr = da && db ? num / Math.sqrt(da * db) : 0;
    // Angles and heights rise and fall together when both sides work together; taking turns, they don't.
    const ampRatio = Math.min(a.amp, b.amp) / Math.max(a.amp, b.amp);   // both sides do the work, not one side plus a weight shift
    if (corr < 0.3 && ampRatio >= 0.5 && (!best || Math.min(a.score, b.score) > best.score)) best = { a, b, score: Math.min(a.score, b.score) };
  }
  return best;
}

/** Count the reps in a recorded stretch of pose frames: [{t (ms), lm, aspect}]. */
export function countAny(frames, { debug = false } = {}) {
  const rows = frames.filter((f) => f && f.lm);
  if (rows.length < 10) return { count: 0, reps: [], signal: null, confidence: 0 };
  const t0 = rows[0].t, n = Math.floor(((rows[rows.length - 1].t - t0) * HZ) / 1000) + 1;
  const per = {};
  for (const f of rows) {
    const s = signals(f.lm, f.aspect ?? 1);
    if (!s) continue;
    for (const [k, v] of Object.entries(s)) if (v != null && Number.isFinite(v)) (per[k] ||= []).push([f.t, v]);
  }
  const cands = [];
  for (const [name, pts] of Object.entries(per)) {
    if (pts.length < rows.length * 0.5) continue;
    const v = smooth(resample(pts, t0, n));
    const p10 = quantile(v, 0.1), p90 = quantile(v, 0.9);
    const amp = p90 - p10;
    if (!(amp >= minAmp(name))) continue;
    const { r, lag } = periodicity(v);
    if (!lag) continue;
    cands.push({ name, v, p10, p90, amp, r, lag, score: r * Math.min(1, amp / (2 * minAmp(name))) });
  }
  // The body moves as a whole: most signals of a real set agree on how long one rep takes. Each
  // signal votes for its rep length (weighted by how clearly it repeats), and the counting uses the
  // clearest signal at the winning length. One that ticks twice per rep (hands passing each other)
  // or once every two reps is outvoted.
  const voters = cands.filter((c) => c.r >= 0.35);
  let best = null;
  if (voters.length) {
    const near = (a, b) => Math.abs(a - b) <= 0.2 * Math.max(a, b);
    let winner = null;
    for (const c of voters) {
      const w = voters.filter((o) => near(o.lag, c.lag)).reduce((t, o) => t + o.score, 0);
      if (!winner || w > winner.w + 1e-9 || (Math.abs(w - winner.w) < 1e-9 && c.lag > winner.lag)) winner = { lag: c.lag, w };
    }
    best = voters.filter((c) => near(c.lag, winner.lag)).sort((x, y) => y.score - x.score)[0];
  }
  if (!best || best.r < 0.35) return { count: 0, reps: [], signal: best?.name ?? null, confidence: best ? round2(best.r) : 0 };

  const alt = alternating(cands);
  let cs, used = best;
  if (alt) {
    cs = [...setCycles(alt.a.v, alt.a.lag, n), ...setCycles(alt.b.v, alt.b.lag, n)].sort((x, y) => x.end - y.end);
  } else {
    cs = setCycles(best.v, best.lag, n);
  }
  const reps = cs.map((c, i) => ({ n: i + 1, t: Math.round(t0 + (c.end * 1000) / HZ), bottom_t: Math.round(t0 + (c.far * 1000) / HZ),
                                   rom: round2(c.rom) }));
  // Rep size against the set's best reps: generic form feedback for any exercise.
  const top = quantile(reps.map((r) => r.rom), 0.75) || 1;
  for (const r of reps) r.short = r.rom < 0.7 * top;
  const res = { count: reps.length, reps, signal: alt ? `${alt.a.name}+${alt.b.name}` : used.name, alternating: !!alt,
                confidence: round2(best.r), period: round2(best.lag / HZ) };
  if (debug) res.candidates = cands.sort((a, b) => b.score - a.score).slice(0, 8).map(({ name, r, lag, amp, score }) =>
    ({ name, r: round2(r), lag: round2(lag / HZ), amp: round2(amp), score: round2(score) }));
  return res;
}

const round2 = (x) => Math.round(x * 100) / 100;

/** Live counting for the workout page: feed frames, read the count. Re-counts the set so far a few
 *  times a second (cheap: a set is at most a few thousand frames). */
export class AnyRepCounter {
  constructor({ everyMs = 400 } = {}) { this.frames = []; this.everyMs = everyMs; this.lastRun = -Infinity; this.result = { count: 0, reps: [] }; }
  push(t, lm, aspect = 1) {
    this.frames.push({ t, lm: lm ? lm.map((p) => [p.x ?? p[0], p.y ?? p[1], p.visibility ?? p[2] ?? 1]) : null, aspect });
    if (t - this.lastRun < this.everyMs) return null;
    this.lastRun = t;
    const before = this.result.count;
    this.result = countAny(this.frames);
    return this.result.count > before ? this.result.reps[this.result.reps.length - 1] : null;
  }
  /** Count the whole set one last time (the end of a set can fall between re-counts). */
  flush() { if (this.frames.length) this.result = countAny(this.frames); return this.result; }
  get count() { return this.result.count; }
}
