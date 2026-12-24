// The home at one minute of a day, worked out from the day's strips. Nothing here touches the page.
// `d` is /api/day: spans run from minute a to minute b, and `steps` say how they went.

const on = (s, m, d) => s.a <= m && (m < s.b || s.live || s.b >= d.length);
const latest = (steps, m) => { let v; for (const [a, x] of steps || []) { if (a > m) break; v = x; } return v; };
const JUST = 2;                                    // minutes that something that happened stays in the picture

export function homeAt(d, m, lanes = d.lanes) {
  return lanes.map((l) => {
    const visit = l.people.findLast((s) => on(s, m, d));
    return {
      room: l.room, people: visit ? latest(visit.steps, m) ?? visit.count : 0,
      doing: visit ? [...new Set(l.activities.filter((s) => on(s, m, d)).map((s) => s.subject))] : [],
      pets: l.pets.filter((s) => on(s, m, d)).map((s) => ({ pet: s.subject, doing: latest(s.steps, m) || "" })),
      news: l.points.filter((p) => p.a <= m && m - p.a < JUST).map((p) => p.text),
    };
  });
}

// Who was at the door then: the last question of each agent.
export const askedAt = (d, m) => [...new Map(d.asked.filter((x) => x.a <= m && m - x.a < JUST).map((x) => [x.agent, x])).values()];

// Every minute at which something is different from before. What happens within a minute is one step.
export function changesOf(d) {
  const all = [0, ...d.lanes.flatMap((l) => [...l.people, ...l.activities, ...l.pets].flatMap((s) => [s.a, ...(s.steps || []).map(([a]) => a), s.b]).concat(l.points.map((p) => p.a))), ...d.asked.map((x) => x.a), d.upto]
    .filter((m) => m >= 0 && m <= d.upto).sort((a, b) => a - b), out = [];
  let first = -9;
  for (const m of all) { if (m - first < 1 && m !== d.upto) out[out.length - 1] = m; else { out.push(m); first = m; } }
  return [...new Set(out)];
}

// 880 -> "2:40 pm", also on the two days a year when the clock jumps.
export function clock(d, m) {
  const t = Math.floor(m + 1e-6) + (d.shift && m >= d.shift[0] ? d.shift[1] : 0), hr = Math.floor(t / 60) % 24;
  return `${hr % 12 || 12}:${String(t % 60).padStart(2, "0")} ${hr < 12 ? "am" : "pm"}`;
}
// "14:40:30" -> 880.5, and a touch more, so that what began that second has begun
export function minuteOf(d, text) {
  const [, hr, min, sec] = /^(\d{1,2}):(\d\d)(?::(\d\d))?$/.exec(text || "") || [];
  if (hr === undefined) return null;
  const t = Number(hr) * 60 + Number(min) + (sec ? Number(sec) / 60 + .06 : 0), m = d.shift && t >= d.shift[0] + Math.max(0, d.shift[1]) ? t - d.shift[1] : t;
  return Math.max(0, Math.min(d.upto, m));
}
