"""What you missed: the few things that mattered since you last looked, not the log.

On an ordinary day a hundred things happen at home and three of them matter. These are the ones told here:
- what stands out against the days before (unusual.py),
- what your alerts told you,
- who came to the door, what they left, and whether it's still there (or went while nobody was home),
- a baby crying, a dog barking, and any alarm,
- when nobody was home, and when each pet ate.

Everything is told once. The doorbell, the courier and the parcel are one line, and an alert about it marks that
line instead of adding another. It's all worked out from the record, so no model is involved.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time as dtime, timedelta, tzinfo
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from .answers import _Env, _merge, company, duration, occasions, stretches_between
from .asking import DOINGS, Question
from .memory import parse_iso
from .story import GAP, SOUND_WORDS, STAYING, at_home, in_the, listed, many, outdoors, people_seen, spot
from .unusual import unusual
from .when import clock

MOST = 6                               # lines
LONGEST = timedelta(days=14)           # who was away for longer gets the last two weeks
SAME = timedelta(minutes=5)            # at the door within this: one visit
NIGHT = (22, 5)
ALARMS = ("smoke_alarm", "glass_breaking")
LEFT_THERE = ("package", "parcel", "letter", "mail", "delivery", "envelope", "box", "flower", "bouquet", "bag")     # what people bring


@dataclass
class Line:
    start: datetime
    text: str
    weight: int                        # what's left out first when there's a lot
    room: str = ""
    end: Optional[datetime] = None
    events: List[int] = field(default_factory=list)
    about: Set[str] = field(default_factory=set)           # what's in it: "doorbell", "package", "people"
    alert: bool = False                # one of your alerts went off for it
    timed: bool = True                 # False for something about the whole time, like when nobody was home


class _Told:
    """The lines, for one stretch of time."""

    def __init__(self, mem, start: datetime, now: datetime, tz: tzinfo, names: Dict[str, str]):
        self.mem, self.start, self.now, self.tz, self.names = mem, start, now, tz, names
        self.lines: List[Line] = []
        self.gaps = stretches_between(company(mem, start, now, now)[0], start, now, now, tz)
        self.today = now.astimezone(tz).date()

    # -- in words

    def at(self, t: datetime, beside: Optional[datetime] = None) -> str:
        """"at 5:46 pm", "yesterday at 5:46 pm", "on Monday at 5:46 pm"."""
        return f"{self.day(t, beside)}at {self.time(t)}"

    def day(self, t: datetime, beside: Optional[datetime] = None) -> str:
        """The day, unless it's clear: it's today, or the same day as what it's said beside."""
        d, near = t.astimezone(self.tz).date(), beside.astimezone(self.tz).date() if beside else self.today
        back = (self.today - d).days
        return "" if d == near else "today " if back <= 0 else "yesterday " if back == 1 else t.astimezone(self.tz).strftime("on %A " if back < 7 else "on %B %-d ")

    def time(self, t: datetime) -> str:
        return t.astimezone(self.tz).strftime("%-I:%M %p").lower()

    def span(self, a: datetime, b: Optional[datetime]) -> str:
        if b is None:
            return f"since {self.day(a)}{'at ' if self.day(a) else ''}{self.time(a)}"
        x, y = self.time(a), self.time(b)
        return f"{self.day(a)}{x[:-3] if x[-3:] == y[-3:] and self.day(a) == self.day(b) else x} to {y}"

    def each(self, xs: Sequence[Any], words: Any) -> str:
        """"yesterday at 7:36 am and today at 7:40 am and 6:05 pm": the day only where it changes."""
        apart = any(self.day(o.start) for o in xs)
        days = [self.day(o.start) or ("today " if apart else "") for o in xs]
        said = [words(o).removeprefix(self.day(o.start)) for o in xs]
        return listed([w.removeprefix("at ") if i and d == days[i - 1] else d + w for i, (w, d) in enumerate(zip(said, days))])

    def events(self, *kinds: str) -> List[Dict[str, Any]]:
        return self.mem.events(self.start, self.now + timedelta(seconds=1), kinds=kinds, limit=50_000)

    # -- the kinds of lines

    def door(self) -> None:
        """Who came to the door, and what they left."""
        seen, _ = people_seen(self.mem, self.start, self.now, self.now)
        passing = {id(v) for v in at_home(self.mem, seen, self.now)[1]}
        rings = [e for e in self.events("sound_detected") if e["subject"] == "doorbell"]
        left = [e for e in self.events("object_appeared") if outdoors(e["room"]) and any(w in e["subject"] for w in LEFT_THERE)]
        near = lambda v: any(abs((parse_iso(e["ts"]) - x).total_seconds()) <= SAME.total_seconds() for e in rings + left for x in (v.start, v.end or self.now))  # noqa: E731
        late = lambda t: (lambda h: h >= NIGHT[0] or h < NIGHT[1])(t.astimezone(self.tz).hour)  # noqa: E731
        came = [v for v in seen if v.start >= self.start and outdoors(v.room) and (v.end or self.now) - v.start < STAYING and (id(v) in passing or near(v) or late(v.start))]
        parts: List[Tuple[datetime, str, Any]] = sorted(
            [(parse_iso(e["ts"]), "ring", e) for e in rings] + [(v.start, "visit", v) for v in came] + [(parse_iso(e["ts"]), "left", e) for e in left], key=lambda p: p[0])
        visits: List[List[Tuple[datetime, str, Any]]] = []
        for p in parts:
            if visits and p[0] - visits[-1][-1][0] <= SAME:
                visits[-1].append(p)
            else:
                visits.append([p])
        for v in visits:
            self.lines.append(self._one_visit(v))

    def _one_visit(self, parts: List[Tuple[datetime, str, Any]]) -> Line:
        rings, people, left = ([x for _, k, x in parts if k == kind] for kind in ("ring", "visit", "left"))
        room = people[0].room if people else (left or rings)[0]["room"]
        said = [f"the doorbell rang{'' if len(rings) == 1 else ' twice' if len(rings) == 2 else f' {len(rings)} times'}"] if rings else []
        if people:
            n, long = max(p.count for p in people), sum(max(1.0, p.minutes(self.now)) for p in people)
            said.append(f"{'someone' if n <= 1 else f'{n} people'} {'was' if n <= 1 else 'were'} {in_the(room)} for {'a minute' if long < 1.5 else duration(long)}")
        things = list({e["subject"]: e for e in left}.values())
        if things:
            said.append(f"{listed([e['subject'] if many(e['subject']) else ('an ' if e['subject'][:1] in 'aeiou' else 'a ') + e['subject'] for e in things])} turned up {spot(things[0]['after'] or things[0]['detail'] or '')}".rstrip())
        text = listed(said)
        text = f"{text[:1].upper()}{text[1:]}."
        events = [e["id"] for e in [*rings, *left]] + [i for p in people for i in p.events]
        for e in things:
            gone, still = self._since(e)
            it = f"The {e['subject']}" if len(things) > 1 else "They" if many(e["subject"]) else "It"
            if gone:
                text += f" {it} {'were' if many(e['subject']) else 'was'} gone {self._went(gone, parts[0][0])}."
                events.append(gone["id"])
            elif still:
                text += f" {it}{' is' if len(things) > 1 else '’re' if it == 'They' else '’s'} still there."
        end = max([p.end or self.now for p in people] + [t for t, _, _ in parts])
        taken = "nobody was home" in text
        return Line(parts[0][0], text, 95 if taken else 60 if things else 55 if rings else 40, room, end, events, {"doorbell"} & {e["subject"] for e in rings} | {e["subject"] for e in things} | ({"people"} if people else set()))

    def _since(self, e: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], bool]:
        """(when it went, whether it's still there): neither when there's no telling."""
        gone = self.mem.events(parse_iso(e["ts"]), self.now + timedelta(seconds=1), camera_ids=[e["camera_id"]], kinds=["object_gone"], subject=e["subject"], limit=1)
        now = next(iter(self.mem.now([e["camera_id"]], self.now)), None)
        return (gone[0] if gone else None), bool(now and now["online"] and any(o == e["subject"] for o, _ in now["objects"]))

    def _went(self, e: Dict[str, Any], beside: Optional[datetime] = None) -> str:
        """"at 5:46 pm", or "at 2:10 pm, while nobody was home": then it wasn't you who took it in."""
        t = parse_iso(e["ts"])
        out = any(g.start + GAP < t and (g.end is None or t < g.end - GAP) for g in self.gaps)
        return self.at(t, beside) + (", while nobody was home" if out else "")

    def gone(self) -> None:
        """A parcel that had been at the door for longer than this, and isn't any more."""
        told = {i for x in self.lines for i in x.events}
        for e in self.events("object_gone"):
            if e["id"] in told or not outdoors(e["room"]) or not any(w in e["subject"] for w in LEFT_THERE):
                continue
            how, t = self._went(e), parse_iso(e["ts"])
            text = f"The {e['subject']} {'were' if many(e['subject']) else 'was'} gone" + (f" from the {e['before']}" if e["before"] else "") + (", while nobody was home." if how.endswith("home") else ".")
            self.lines.append(Line(t, text, 95 if how.endswith("home") else 50, e["room"], None, [e["id"]], {e["subject"]}))

    def odd(self) -> None:
        """What stands out, on each of the days."""
        d, today = self.start.astimezone(self.tz).date(), self.now.astimezone(self.tz).date()
        over: Dict = {}
        while d <= today:
            midnight = datetime.combine(d, dtime(0), self.tz)
            upto = self.now if d == today else datetime.combine(d + timedelta(days=1), dtime(0), self.tz) - timedelta(seconds=1)
            env = _Env(Question("", "unusual"), self.mem, self.mem, midnight, upto, "today", upto, self.tz, self.names, False, midnight, over=over)
            days = env._past_days()
            for u in unusual(env, days, d < today) if len(days) >= 3 else []:
                o = u.occasion
                if (o.start if o else u.at) < self.start:
                    continue
                same = next((x for x in self.lines if o and set(o.events) & set(x.events)), None)
                if same is None:
                    text = u.text.replace(f" at {self.time(o.start)}", "", 1) if o else u.text                       # the time is said beside it
                    self.lines.append(Line(o.start if o else u.at, text + ".", 90, o.room if o else "", o.end if o else None, list(o.events) if o else []))
                else:
                    same.weight = max(90, same.weight)
                    if o.end is not None and o.end > o.start and same.about == {"people"}:       # at night: this says it all
                        same.text = u.text + "."
            d += timedelta(days=1)

    def sounds(self) -> None:
        for name in (*ALARMS, "baby_crying", "dog_bark"):
            xs = _merge(occasions(Question("", "", "sound", name), self.mem, self.start, self.now + timedelta(seconds=1), self.now, self.tz), timedelta(minutes=15))
            if not xs or any(set(x.events) & set(o.events) for x in self.lines for o in xs[-1:]):
                continue
            what, n = SOUND_WORDS[name], len(xs)
            text = f"{what}." if n == 1 else f"{what} {'twice' if n == 2 else f'{n} times'}, the last time {self.at(xs[-1].start)}."
            self.lines.append(Line(xs[-1].start, text, 100 if name in ALARMS else 30 if name == "baby_crying" else 20, xs[-1].room if len({x.room for x in xs}) == 1 else "", None, [i for x in xs for i in x.events], {name}))

    def nobody_home(self) -> None:
        gaps = self.gaps
        if not gaps:
            return
        total, top = sum(g.minutes(self.now) for g in gaps), max(gaps, key=lambda g: g.minutes(self.now))
        text = f"Nobody was home {self.each(gaps, lambda g: self.span(g.start, g.end))}." if len(gaps) <= 3 else \
            f"Nobody was home {len(gaps)} times, for about {round(total / 60)} hours. The longest was {self.day(top.start).strip()}{', ' if self.day(top.start) else ''}{self.span(top.start, top.end).removeprefix(self.day(top.start))}."
        if len(gaps) == 1 and gaps[0].end is None:
            text = f"Nobody has been home {self.span(gaps[0].start, None)}."
        self.lines.append(Line(gaps[-1].start, text, 35, "", gaps[-1].end or self.now, about={"nobody"}, timed=False))

    def meals(self) -> None:
        eat = next(d for d in DOINGS if d.key == "eat")
        for pet in sorted({e["subject"] for e in self.events("pet_appeared", "pet_activity")}):
            xs = [o for o in occasions(Question("", "", "pet_doing", pet, eat), self.mem, self.start, self.now + timedelta(seconds=1), self.now, self.tz) if o.start > self.start]
            if xs:
                name = self.names.get(pet) or f"The {pet}"
                when = self.each(xs, lambda o: self.at(o.start)) if len(xs) <= 3 else f"{len(xs)} times, the last time {self.at(xs[-1].start)}"
                self.lines.append(Line(xs[-1].start, f"{name} ate {when}.", 25, xs[-1].room if len({o.room for o in xs}) == 1 else "", None, [i for o in xs for i in o.events], timed=False))

    def alerts(self, alerts: Sequence[Dict[str, Any]]) -> None:
        """An alert about something that's already here marks it. Any other gets its own line."""
        for a in sorted(alerts, key=lambda a: a["ts"]):
            t = parse_iso(a["ts"])
            if t < self.start or t > self.now:
                continue
            nobody = not a["room"] and a["text"].startswith("Nobody has been in view") and any(g.start <= t <= (g.end or self.now) for g in self.gaps)
            near = lambda x: "nobody" in x.about if nobody else x.timed and x.start - SAME <= t <= (x.end or x.start) + SAME and (x.room.lower() == a["room"].lower() or a["subject"] in x.about)  # noqa: E731, B023
            same = next((x for x in self.lines if near(x)), None)
            if same is not None:
                same.alert = True
            else:
                self.lines.append(Line(t, a["text"].rstrip(".") + ".", 80, a["room"], alert=True))


def missed(mem, alerts: Sequence[Dict[str, Any]], start: datetime, now: datetime, tz: tzinfo, names: Optional[Dict[str, str]] = None) -> List[Line]:
    """What mattered between two moments, the newest first. `alerts` are the ones that went off, told in the resident's words."""
    told = _Told(mem, max(start, now - LONGEST), now, tz, names or {})
    told.door()
    told.gone()
    told.odd()
    told.sounds()
    told.nobody_home()
    told.meals()
    told.alerts(alerts)
    best = sorted(told.lines, key=lambda x: (-x.weight - 40 * x.alert, -x.start.timestamp()))[:MOST]
    return sorted(best, key=lambda x: (not x.timed, -x.start.timestamp() if x.timed else -x.weight))


def label(start: datetime, now: datetime, tz: tzinfo) -> str:
    """"at 7:05 am", "yesterday at 10:40 pm", "on Monday at 8:10 am", "on December 2"."""
    a, back = start.astimezone(tz), (now.astimezone(tz).date() - start.astimezone(tz).date()).days
    if back >= 7:
        return a.strftime("on %B %-d")
    return ("" if back <= 0 else "yesterday " if back == 1 else a.strftime("on %A ")) + f"at {clock(a)}"


__all__ = ["missed", "label", "Line", "MOST", "LONGEST"]
