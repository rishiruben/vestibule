"""What's different today, compared with this home's own last two weeks.

A few rules that are easy to check by hand, because a false alarm about your home is worse than silence:
- a pet that eats around this time on most days hasn't been seen eating,
- nobody has been in view yet, long after someone usually is,
- someone was in a room in the small hours, where nobody was at that time in all those days,
- a sound that wasn't heard before, or a thing that wasn't seen before and stayed.
A camera that's off can't have seen anything, so what it usually sees is left out.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from statistics import median
from typing import TYPE_CHECKING, List, Optional

from .asking import DOINGS
from .memory import parse_iso
from .story import SOUND_WORDS, in_the, many, spot

if TYPE_CHECKING:
    from .answers import Occasion, _Env

LATE = 90              # minutes after the usual time
STAYED = timedelta(minutes=10)
SMALL_HOURS = timedelta(hours=5)
MOST_NEW = 3


@dataclass
class Unusual:
    text: str
    at: datetime                       # the first moment it could be told
    occasion: Optional["Occasion"] = None
    pet: str = ""


def unusual(env: "_Env", days: List[datetime], over: bool = False, alert: str = "") -> List[Unusual]:
    """The day `env.now` is in, against `days`, the midnights of the days before it (newest first). `over`: that day
    has passed. `alert`: one for each missed meal. "now" is what's to be told now, "tried" is all that would have
    been: an alert goes off as soon as something is late, also when it comes after all."""
    from .answers import Occasion
    s, out, today0 = env.say, [], env.midnight
    minute = lambda t: (lambda x: x.hour * 60 + x.minute)(t.astimezone(env.tz))  # noqa: E731
    when = lambda m: today0 + timedelta(minutes=round(m))  # noqa: E731
    now_m = minute(env.now)
    # A camera that's off now. For a day that's over: one that recorded nothing at all that day.
    off = {t["room"] for t in env.view.now(None, env.now) if not t["online"]} if not over else \
        {c.room for c in env.view.cameras()} - {e["room"] for e in env.view.events(today0, env.now, limit=50_000)}

    eat = next(d for d in DOINGS if d.key == "eat")
    for pet in sorted({e["subject"] for e in env.view.events(days[-1], env.now, kinds=["pet_appeared"], limit=50_000)}):
        q = env.ask("pet_doing", pet, doing=eat)
        at, before = env.usual_times(q, days)
        if {o.room for o in before} & off:
            continue
        fed = [minute(o.start) for o in env.find(today0, env.now, q)]
        late = [m for m in at if now_m >= m + LATE and not any(abs(f - m) <= 120 and not (alert == "tried" and f >= m + LATE) for f in fed)]
        name = env.pet_name(pet)
        for ms in ([[m] for m in late] if alert else [late] if late else []):
            out.append(Unusual(f"{name[:1].upper() + name[1:]} {'wasn’t' if over else 'hasn’t been'} seen eating around {' or '.join(env._clock(m) for m in ms)}, as on most days", when(ms[0] + LATE), pet=pet))

    # A delivery at the door isn't someone who's up.
    home = lambda a, b: [max(o.start, a) for o in env.home(a, b) if o.end is None or o.end > a]  # noqa: E731
    firsts = [minute(v[0]) for v in (home(d + SMALL_HOURS, d + timedelta(days=1)) for d in days) if v]
    if len(firsts) >= max(3, len(days) * 0.8) and not off:
        by = max(median(firsts) + LATE, max(firsts) + 30)
        if now_m >= by and not home(today0 + SMALL_HOURS, when(by) if alert == "tried" else env.now):
            where = "in view indoors" if env.door else "in view"
            out.append(Unusual(f"Nobody {f'was {where} all day' if over else f'has been {where} yet today'}, and usually someone is by {env._clock(round(median(firsts)))}", when(by)))

    if env.now > today0:
        for room in sorted({c.room.lower() for c in env.view.cameras()}):
            q, end = env.ask("people", rooms=[room]), min(env.now, today0 + SMALL_HOURS)
            tonight = env.find(today0, end, q)
            if tonight and not any(env.find(d, d + SMALL_HOURS, q) for d in days):
                o = tonight[0]
                out.append(Unusual(f"{'1 person was' if o.count == 1 else f'{o.count} people were'} {in_the(o.room)} {s.span(o.start, o.end)}, and nobody else was there at night in {len(days)} days", o.start, o))

    new = []
    kinds = ["object_appeared", "sound_detected"]
    known = {(e["kind"], e["subject"]) for e in env.view.events(days[-1], today0, kinds=kinds, limit=50_000)}
    gone = {(e["subject"], e["room"]): parse_iso(e["ts"]) for e in env.view.events(today0, env.now, kinds=["object_gone"], limit=50_000)}
    for e in env.view.events(today0, env.now, kinds=kinds, limit=50_000):
        t = parse_iso(e["ts"])
        if (e["kind"], e["subject"]) in known:
            continue
        known.add((e["kind"], e["subject"]))
        o = Occasion(t, t, e["room"], [e["id"]])
        if e["kind"] == "sound_detected":
            new.append(Unusual(f"{SOUND_WORDS.get(e['subject'], e['text'])} {in_the(e['room'])} at {s.time(t)}, for the first time in {len(days)} days", t, o))
        elif gone.get((e["subject"], e["room"]), env.now) - t >= STAYED:
            a = "" if many(e["subject"]) else "an " if e["subject"][:1] in "aeiou" else "a "
            text = f"{a}{e['subject']} turned up {spot(e['after'] or e['detail'] or '')}".rstrip()
            new.append(Unusual(f"{text[:1].upper()}{text[1:]}, {in_the(e['room'])} at {s.time(t)}, for the first time in {len(days)} days", t, o))
    return out + new[:MOST_NEW]


__all__ = ["unusual", "Unusual"]
