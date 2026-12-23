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
    occasion: Optional["Occasion"] = None
    pet: str = ""


def unusual(env: "_Env", days: List[datetime], over: bool = False) -> List[Unusual]:
    """The day `env.now` is in, against `days`, the midnights of the days before it (newest first). `over`: that day has passed."""
    from .answers import Occasion
    s, out, today0 = env.say, [], env.midnight
    minute = lambda t: (lambda x: x.hour * 60 + x.minute)(t.astimezone(env.tz))  # noqa: E731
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
        late = [m for m in at if now_m >= m + LATE and not any(abs(f - m) <= 120 for f in fed)]
        if late:
            name = env.pet_name(pet)
            out.append(Unusual(f"{name[:1].upper() + name[1:]} {'wasn’t' if over else 'hasn’t been'} seen eating around {' or '.join(env._clock(m) for m in late)}, as on most days", pet=pet))

    people = env.ask("people")
    firsts = [minute(v[0].start) for v in (env.find(d + SMALL_HOURS, d + timedelta(days=1), people) for d in days) if v]
    if len(firsts) >= max(3, len(days) * 0.8) and not off and now_m >= max(median(firsts) + LATE, max(firsts) + 30) and not env.find(today0 + SMALL_HOURS, env.now, people):
        out.append(Unusual(f"Nobody {'was in view all day' if over else 'has been in view yet today'}, and usually someone is by {env._clock(round(median(firsts)))}"))

    if env.now > today0:
        for room in sorted({c.room.lower() for c in env.view.cameras()}):
            q, end = env.ask("people", rooms=[room]), min(env.now, today0 + SMALL_HOURS)
            tonight = env.find(today0, end, q)
            if tonight and not any(env.find(d, d + SMALL_HOURS, q) for d in days):
                o = tonight[0]
                out.append(Unusual(f"{'1 person was' if o.count == 1 else f'{o.count} people were'} {in_the(o.room)} {s.span(o.start, o.end)}, and nobody else was there at night in {len(days)} days", o))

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
            new.append(Unusual(f"{SOUND_WORDS.get(e['subject'], e['text'])} {in_the(e['room'])} at {s.time(t)}, for the first time in {len(days)} days", o))
        elif gone.get((e["subject"], e["room"]), env.now) - t >= STAYED:
            a = "" if many(e["subject"]) else "an " if e["subject"][:1] in "aeiou" else "a "
            text = f"{a}{e['subject']} turned up {spot(e['after'] or e['detail'] or '')}".rstrip()
            new.append(Unusual(f"{text[:1].upper()}{text[1:]}, {in_the(e['room'])} at {s.time(t)}, for the first time in {len(days)} days", o))
    return out + new[:MOST_NEW]


__all__ = ["unusual", "Unusual"]
