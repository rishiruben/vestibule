// When you last looked, for "what you missed". It's kept on this device only, so your phone and your
// partner's each have their own. You're looking while you touch, scroll or type; half an hour without that,
// and the next time is a new visit. Times are the home's own, whatever this device's clock says.
const GONE = 30 * 60e3;
let home = 0, heard = 0, touched = 0;
export const looked = { since: null, onreturn: null };
const now = () => home + performance.now() - heard;
const iso = (t) => new Date(t).toISOString().slice(0, 19) + "Z";
const stored = () => { try { return JSON.parse(localStorage.getItem("looked")) || {}; } catch { return {}; } };

function look() {
  if (!home || document.visibilityState !== "visible") return;
  const was = stored(), t = now(), before = looked.since;
  looked.since = was.last && t - was.last > GONE ? iso(was.last) : was.since ?? null;
  try { localStorage.setItem("looked", JSON.stringify({ last: Math.max(t, was.last || 0), since: looked.since })); } catch { /* a private window: then it's always about today */ }
  if (touched && before !== looked.since) looked.onreturn?.();
  touched = performance.now();
}
// The home says what time it is. The first time it does, that's you opening the app.
export function hear(ts) {
  home = Date.parse(ts); heard = performance.now();
  if (!touched) look();
}
for (const what of ["pointerdown", "pointermove", "keydown", "wheel", "touchstart"]) addEventListener(what, () => { if (performance.now() - touched > 15e3) look(); }, { passive: true, capture: true });
