"""Questions with an exact answer: how long, how many times, when last, usually, at 3 pm, while we were out.

asking.py turns a question into what's asked, about whom, where and when. This module works that out
from the record. No model is involved, so numbers and times are always right, and it takes milliseconds.

Everything is read through the view it's given. For an agent that's its `PolicyView`, so an answer can
only be made of what that agent may see. What a house rule kept out of this particular answer is noted
for the resident's receipts, and the agent gets the same words whether something was held back or
never happened.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import datetime, time as dtime, timedelta, timezone, tzinfo
from statistics import median
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .asking import DOINGS, MENTIONS, Question, Unshared, quiet, read
from .changes import canon_name
from .memory import parse_iso
from .story import FOLDS, GAP, SOUND_WORDS, Span, at_home, event_words, in_the, listed, many, moments, now_words, one, people_seen, pet_doing, say, spans, spot, total_minutes
from .when import When, clock

HOME_GAP = timedelta(minutes=20)       # walking from room to room isn't leaving home
AWAY = timedelta(minutes=45)           # nobody in view for this long: out, probably
DAYTIME = (9, 22)                      # ... but people sleep where no camera looks, and some of them late:
BY_DAY = timedelta(hours=5)            # with a night in it, that takes this long between those hours
MOVED = timedelta(minutes=15)          # gone from one room, there in the next: carried, not new
USUAL_DAYS = 14
DOES = {"sleep": "sleeps", "eat": "eats", "drink": "drinks", "play": "plays", "walk": "walks around", "wait": "waits"}       # a pet's day
KINDS = {"people": "presence", "activity": "activities", "pet": "pets", "pet_doing": "pets", "thing": "objects", "food": "food", "sound": "audio", "sensor": "sensors", "plant": "plants"}


@dataclass
class Occasion:
    """One time it happened."""
    start: datetime
    end: Optional[datetime]                # None: still going on. Equal to start: a moment
    room: str = ""
    events: List[int] = field(default_factory=list)
    count: int = 0
    words: str = ""
    last: str = ""                         # the room it ended in, when it went through several

    def minutes(self, now: datetime) -> float:
        return max(0.0, ((self.end or now) - self.start).total_seconds() / 60)


@dataclass
class Computed:
    text: str
    ask: str = ""
    label: str = ""
    times: List[Occasion] = field(default_factory=list)
    data: Dict[str, Any] = field(default_factory=dict)
    strip: List[Dict[str, Any]] = field(default_factory=list)      # one row per day, for drawing
    head: str = ""                                                 # a list reads as a heading and lines
    lines: List[str] = field(default_factory=list)
    question: Optional[Question] = None


# ---------------------------------------------------------------------------- what happened, as occasions

def _of(s: Span) -> Occasion:
    return Occasion(s.start, s.end, s.room, list(s.events), s.count, listed(s.doing))


def _merge(xs: List[Occasion], gap: timedelta, per_room: bool = True) -> List[Occasion]:
    """Occasions that overlap or nearly touch are one."""
    out: List[Occasion] = []
    for o in sorted(xs, key=lambda o: o.start):
        p = next((p for p in reversed(out) if not per_room or p.room == o.room), None)
        if p is not None and (p.end is None or o.start - p.end <= gap):
            p.last = o.room if p.end is not None and (o.end is None or o.end >= p.end) else p.last
            p.end = None if p.end is None or o.end is None else max(p.end, o.end)
            p.count, p.events = max(p.count, o.count), p.events + [i for i in o.events if i not in p.events]
            if o.room not in p.room.split(", "):
                p.room += f", {o.room}"
        else:
            out.append(Occasion(o.start, o.end, o.room, list(o.events), o.count, o.words, o.last or o.room))
    return out


def occasions(x: Question, mem, start: datetime, end: datetime, now: datetime, tz: tzinfo) -> List[Occasion]:
    """Every time it happened between two moments, oldest first."""
    ids = None if x.rooms is None else [c.id for c in mem.cameras() if c.room.lower() in x.rooms]

    def between(*kinds: str, since: Optional[datetime] = None) -> List[Dict[str, Any]]:
        return mem.events(since or start, end, camera_ids=ids, kinds=kinds or None, limit=50_000)

    def point(e: Dict[str, Any], words: str = "") -> Occasion:
        t = parse_iso(e["ts"])
        return Occasion(t, t, e["room"], [e["id"]], words=words)

    out: List[Occasion] = []
    if x.about == "people":
        out = [_of(s) for s in spans(mem, start, end, now=now, camera_ids=ids) if s.kind == "people"]
        if x.rooms is None:
            out = _merge(out, HOME_GAP, per_room=False)
    elif x.about == "activity" and x.doing:
        ss = spans(mem, start, end, now=now, camera_ids=ids)
        out = _merge([_of(s) for s in ss if s.kind == "activity" and re.search(x.doing.seen, s.subject)], GAP)
        for o in out:                       # how many people were in the room meanwhile
            o.count = max((v.count for v in ss if v.kind == "people" and v.room == o.room and v.start <= (o.end or now) and (v.end or now) >= o.start), default=0)
    elif x.about == "pet":
        out = _merge([_of(s) for s in spans(mem, start, end, now=now, camera_ids=ids) if s.kind == "pet" and x.subject in ("pet", s.subject)], GAP)
    elif x.about == "pet_doing" and x.doing:
        out = _merge([_of(s) for s in pet_doing(mem, start, end, now=now, camera_ids=ids) if x.subject in ("pet", s.subject) and any(re.search(x.doing.seen, d) for d in s.doing)], GAP)
    elif x.about == "thing":
        evs = [e for e in mem.events(start - 2 * MOVED, end, kinds=["object_appeared", "object_gone"], limit=50_000) if _same_thing(e["subject"], x.subject)]
        for e in evs:
            t = parse_iso(e["ts"])
            if t < start or (ids is not None and e["camera_id"] not in ids) or (e["kind"] == "object_gone") != x.gone:
                continue
            near = [g for g in evs if g["kind"] == "object_gone" and g["subject"] == e["subject"]]
            if not x.gone and any(abs(parse_iso(g["ts"]) - t) <= MOVED if g["room"] != e["room"] else timedelta() <= t - parse_iso(g["ts"]) <= 2 * MOVED for g in near):
                continue                    # carried here from another room, or out of view for a moment: not a new one
            out.append(point(e, (e["before"] if x.gone else e["after"] or e["detail"]) or ""))
    elif x.about == "food":
        out = [point(e) for e in between("food_appeared") if not x.subject or _same_thing(e["subject"], x.subject)]
    elif x.about == "sound":
        out = [point(e) for e in between("sound_detected") if e["subject"] == x.subject]
    elif x.about == "sensor":
        out = [point(e, e["text"]) for e in between("sensor_changed") if e["subject"] == x.subject and (not x.state or re.search(rf"\b{x.state}", e["text"].lower()))]
    elif x.about == "plant":
        kinds = ["plant_watered"] if x.state == "water" else ["plant_watered", "plant_needs_water", "plant_unwell", "plant_recovered"]
        out = [point(e, e["text"]) for e in between(*kinds) if not x.subject or e["subject"] == x.subject]
    elif x.about == "mention":
        p, tagged = MENTIONS[x.subject], re.compile(r'"children(?::\w+)?"')      # the scene itself was marked as having a child in it
        out = [point(e, event_words(e)) for e in between() if re.search(rf"\b(?:{p})\b", " ".join(str(e[k] or "") for k in ("text", "subject", "detail")).replace("_", " "))
               or tagged.search(str(e.get("tags") or "").replace("'", '"'))]
        out = _merge(out, timedelta(hours=1))
    if x.hours:
        out = [o for o in out if x.hours[0] <= (h := o.start.astimezone(tz).hour + o.start.astimezone(tz).minute / 60) < x.hours[1]]
    return sorted(out, key=lambda o: o.start)


def not_asleep(gone: datetime, tz: tzinfo, by_day: timedelta = BY_DAY) -> datetime:
    """From when on nobody in view since `gone` can't be because they're asleep."""
    d, left = gone.astimezone(tz).date(), by_day
    while True:
        a, b = (datetime.combine(d, dtime(h), tz).astimezone(timezone.utc) for h in DAYTIME)
        a = max(a, gone)
        if b - a >= left:
            return a + left
        left, d = left - max(b - a, timedelta()), d + timedelta(days=1)


def everyone_out(gone: datetime, at: datetime, tz: tzinfo, least: timedelta = AWAY, *, back: bool = False, by_day: timedelta = BY_DAY) -> bool:
    """Whether nobody in view from one moment to another means that nobody was home. `back`: then someone was seen again."""
    a, b = gone.astimezone(tz), at.astimezone(tz)
    night = a.date() != b.date() or a.hour < 5 or (b.hour >= DAYTIME[1] and not back)
    return at - gone >= least and (not night or at >= not_asleep(gone, tz, by_day))


def stretches_between(marks: List[Occasion], start: datetime, end: datetime, now: datetime, tz: tzinfo, least: timedelta = AWAY) -> List[Occasion]:
    """The stretches between times people were home, or gave a sign of it, that were long enough to have been out."""
    out = []
    for a, b in zip(marks, marks[1:] + [None]):
        until = b.start if b is not None else end
        if a.end is not None and until > start and everyone_out(a.end, until, tz, least, back=b is not None):
            out.append(Occasion(max(a.end, start), None if b is None and end >= now else until, a.last or a.room))
    return out


def company(mem, start: datetime, end: datetime, now: datetime) -> Tuple[List[Occasion], List[Occasion]]:
    """When someone was home, from the last time before `start` on, and when someone was only at the door."""
    home, door = at_home(mem, people_seen(mem, start, end, now)[0], now)
    return _merge([_of(s) for s in home], HOME_GAP, per_room=False), [_of(s) for s in door]


def _same_thing(subject: str, want: str) -> bool:
    want = canon_name(want)
    return subject == want or want in subject.split() or subject in want.split()


# ---------------------------------------------------------------------------- saying it

def duration(minutes: float) -> str:
    """"1 hour 50 minutes"."""
    m = round(minutes)
    if m < 1:
        return "less than a minute"
    if m < 60:
        return f"{m} minute{'' if m == 1 else 's'}"
    if m >= 180:
        m = round(m / 5) * 5
    h, r = divmod(m, 60)
    return f"{h} hour{'' if h == 1 else 's'}" + (f" {r} minute{'' if r == 1 else 's'}" if r else "")


def _about(minutes: float) -> str:
    """"about 2 hours 40 minutes", and "about 37 hours" for a week: the minutes say nothing then."""
    return f"about {duration(minutes if minutes < 24 * 60 else round(minutes / 60) * 60)}" if minutes >= 10 else duration(minutes)


def _times(n: int) -> str:
    return "once" if n == 1 else "twice" if n == 2 else f"{n} times"


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:]


class _Say:
    """Words for one question: who, what they did, and when."""

    def __init__(self, x: Question, now: datetime, tz: tzinfo, names: Dict[str, str]):
        self.x, self.now, self.tz, self.names = x, now, tz, names

    def pet(self, kind: str) -> str:
        return self.names.get(kind) or f"the {kind}"

    @property
    def who(self) -> str:
        if self.x.about in ("pet", "pet_doing"):
            return "A pet" if self.x.subject == "pet" else _cap(self.pet(self.x.subject))
        return "Someone"

    @property
    def place(self) -> str:
        return " or ".join(in_the(r) for r in self.x.rooms or [])

    @property
    def did(self) -> str:                  # "cooked", "was in the kitchen"
        if self.x.doing:
            return " ".join(filter(None, (self.x.doing.past or f"was {say(self.x.doing.ing)}", self.place)))
        return f"was {self.place or 'in view'}"

    @property
    def doing(self) -> str:                # "cooking in the kitchen", "in the kitchen"
        if self.x.doing:
            return " ".join(filter(None, (say(self.x.doing.ing), self.place)))
        return self.place or "in view"

    def local(self, t: datetime) -> datetime:
        return t.astimezone(self.tz)

    def time(self, t: datetime) -> str:
        t = self.local(t)
        return {0: "midnight", 12: "noon"}.get(t.hour, "") if t.minute == 0 and t.hour in (0, 12) else t.strftime("%-I:%M %p").lower()

    def day(self, t: datetime) -> str:
        """"yesterday", "on Friday", "on December 3". Today is only named when the question covers more days."""
        back = (self.local(self.now).date() - self.local(t).date()).days
        if back <= 0:
            return "today" if self.x.when and self.x.when.days > 1 else ""
        return "yesterday" if back == 1 else self.local(t).strftime("on %A" if back < 7 else "on %B %-d")

    def at(self, t: datetime, said: bool = False) -> str:
        """"at 7:10 am", "yesterday at 7:10 am". `said`: the sentence already names the day the question is about."""
        return f"at {self.time(t)}" if said and self.one_day(t) else f"{self.day(t)} at {self.time(t)}".strip()

    def one_day(self, t: datetime) -> bool:
        """Whether the question is about a single day, the one this moment is on."""
        w = self.x.when
        return self.local(t).date() == self.local(self.now if w is None else w.start).date() and (w is None or w.days <= 1)

    def span(self, a: datetime, b: Optional[datetime]) -> str:
        """"6:09 to 7:22 pm", "since 7:57 pm"."""
        s = self.time(a)
        if b is None:
            return f"since {s}"
        e = self.time(b)
        if s == e:
            return f"at {s}"
        if s[-3:] == e[-3:] and s[-3:] in (" am", " pm") and self.local(a).date() == self.local(b).date():
            s = s[:-3]
        return f"{s} to {e}"

    def spans(self, xs: List[Occasion], most: int = 4) -> str:
        """Like `span`, with the day when it isn't clear from the question."""
        return listed([self.span(o.start, o.end) if self.one_day(o.start) else f"{self.day(o.start) or 'today'} {self.span(o.start, o.end)}" for o in xs], most, "times")

    def list_times(self, xs: List[Occasion], most: int = 5) -> str:
        """"at 7:40 am and 6:12 pm"; over several days "yesterday at 7:40 am and today at 6:12 pm"."""
        if all(self.one_day(o.start) for o in xs):
            return "at " + listed([self.time(o.start) for o in xs], most, "times")
        return listed([f"{self.day(o.start) or 'today'} at {self.time(o.start)}" for o in xs], most, "times")

    def where(self, o: Occasion) -> str:
        """", in the kitchen", unless the question named the room or it was in several."""
        return f", {in_the(o.room)}" if o.room and (not self.x.rooms or self.x.outside) and "," not in o.room else ""

    def told(self, m: Dict[str, Any]) -> str:
        """One moment of the day: "Biscuit in the living room, 1:10 to 3:40 pm, sleeping"."""
        t, end = parse_iso(m["start"]), parse_iso(m["end"]) if m["end"] else None
        if m["type"] == "event":
            where = "" if m["kind"].startswith(("plant", "sensor")) else f", {in_the(m['room'])}"
            return f"{m['text']}{where} {self.at(t, said=True)}"
        if m["type"] == "pet":
            who, doing = _cap(self.pet(m["pet"])), m["text"][len(m["pet"]):].strip()
        else:
            who, doing = "1 person" if m["count"] == 1 else f"{m['count']} people", re.sub(r"^\d+ (?:person|people)\s*", "", m["text"])
        day = "" if self.one_day(t) else self.day(t)
        company = f", with {listed([self.pet(k) for k in m['with']])}" if m["with"] else ""
        return f"{who} {in_the(m['room'])}, {day + ' ' if day else ''}{self.span(t, end)}" + (f", {doing}" if doing else "") + company


def _strip(xs: List[Occasion], start: datetime, end: datetime, now: datetime, tz: tzinfo) -> List[Dict[str, Any]]:
    """One row per day, in minutes after midnight, so the app can draw it. At most the last two weeks."""
    rows, today = [], now.astimezone(tz).date()
    last = (end - timedelta(seconds=1)).astimezone(tz).date()
    d = max(start.astimezone(tz).date(), last - timedelta(days=13))
    while d <= last:
        a, b = (datetime.combine(d + timedelta(days=k), datetime.min.time(), tz) for k in (0, 1))
        mins = lambda t: round((t.astimezone(tz).replace(tzinfo=None) - a.replace(tzinfo=None)).total_seconds() / 60)  # noqa: E731
        bars = [[max(0, mins(max(o.start, a))), min(1440, mins(min(o.end or now, b)))] for o in xs if o.end != o.start and o.start < b and (o.end or now) > a]
        rows.append({"date": d.isoformat(), "day": "Today" if d == today else "Yesterday" if d == today - timedelta(days=1) else d.strftime("%a %-d"),
                     "bars": bars, "points": [mins(o.start) for o in xs if o.end == o.start and a <= o.start < b], "upto": mins(now) if d == today else 1440})
        d += timedelta(days=1)
    return rows


# ---------------------------------------------------------------------------- the way in

def answer(question: str, view, *, now: datetime, tz: tzinfo, names: Optional[Dict[str, str]] = None, after: Sequence[str] = ()) -> Optional[Computed]:
    """The exact answer to a question, or None if it isn't one of these. Raises Unshared when an agent
    would need more access to hear it."""
    agent = hasattr(view, "grant")
    names = {} if agent else names or {}       # the household's own names are never sent to agents
    try:
        x = read(question, view, now, tz, names, after)
    except Unshared as u:
        if agent:
            raise
        return Computed(f"No camera covers the {u.room}.", "room")
    if x is None:
        return None
    if agent:
        _may_know(x, view)
    start, end, label, asked_from = _window(x, view, now, tz)
    env = _Env(x, quiet(view), view, start, end, label, now, tz, names, agent, asked_from)
    c = getattr(env, f"do_{x.ask}")()
    if c is None:
        return None
    c.question, c.ask, c.label = x, x.ask, label
    if x.note:
        c.text += f" {x.note}"
    if agent:
        env.note_held()
    return c


def _may_know(x: Question, view) -> None:
    kind = KINDS["food" if x.ask == "foods" else x.about] if x.ask == "foods" or x.about in KINDS else ""
    if x.ask in ("away", "empty", "left_home", "came_home"):
        kind = "presence"
    if kind and not any(view.grant.allows(c.id, kind) for c in view.cameras() if x.rooms is None or c.room.lower() in x.rooms):
        raise Unshared(kind=kind)
    if kind in ("presence", "activities") and view.presence_hidden:
        raise Unshared(kind="hidden")


def _window(x: Question, view, now: datetime, tz: tzinfo) -> Tuple[datetime, datetime, str, datetime]:
    """From when, until when, and how to say it. Never further back than the record, or this agent's access, goes.
    Last: from when it was asked about, for noting what was held back (which can be older than anything this agent sees)."""
    midnight = datetime.combine(now.astimezone(tz).date(), datetime.min.time(), tz)
    w = x.when
    if w is None:
        w = When(datetime(2000, 1, 1, tzinfo=tz), now, "", ever=True) if x.ask in ("last", "ended") else \
            When(midnight - timedelta(days=USUAL_DAYS), now, "", ever=True) if x.ask in ("usual", "compare") else When(midnight, now, "today")
    hours = view.grant.history_hours if hasattr(view, "grant") else None
    reach = now - timedelta(hours=hours) if hours is not None else None
    if reach is not None and w.start < reach:
        span = f"{hours:g} hours" if hours != 1 else "hour"
        return min(reach, w.end), w.end, w.label if w.ever or w.end - w.start <= timedelta(hours=26) else f"in the last {span if hours <= 72 else f'{hours / 24:g} days'}", reach
    e = quiet(view).events(None, now, limit=1)
    first = parse_iso(e[0]["ts"]) if e else None
    if first is None or first <= w.start or first >= w.end:
        return w.start, w.end, w.label, w.start
    long = not w.ever and w.end - w.start > timedelta(hours=26) and first.astimezone(tz).date() > w.start.astimezone(tz).date()
    return first, w.end, f"since {first.astimezone(tz).strftime('%A, %B %-d')}" if long else w.label, w.start


# ---------------------------------------------------------------------------- the answers

@dataclass
class _Env:
    x: Question
    view: Any                 # takes no notes of what's held back
    loud: Any                 # the view itself
    start: datetime
    end: datetime
    label: str
    now: datetime
    tz: tzinfo
    names: Dict[str, str]
    agent: bool
    asked_from: datetime
    looked: List[Tuple[Question, datetime, datetime]] = field(default_factory=list)
    door: List[Occasion] = field(default_factory=list)       # when someone was only at the door
    over: Optional[Dict[Tuple, Any]] = None                   # what was worked out about days that are over, when several are tried in a row

    def __post_init__(self):
        self.say = _Say(self.x, self.now, self.tz, self.names)
        self.midnight, self.first = datetime.combine(self.now.astimezone(self.tz).date(), datetime.min.time(), self.tz), self.start

    def find(self, start: Optional[datetime] = None, end: Optional[datetime] = None, x: Optional[Question] = None) -> List[Occasion]:
        a, b, x = start or self.start, end or self.end, x or self.x
        self.looked.append((x, a, b))
        return self._once((x.about, x.subject, x.doing and x.doing.key, tuple(x.rooms or ()), x.gone, x.state), a, b, lambda: occasions(x, self.view, a, b, self.now, self.tz))

    def _once(self, what: Tuple, a: datetime, b: datetime, work: Callable[[], Any]) -> Any:
        """A day that's over doesn't change, so trying an alert on two weeks looks at each day only once."""
        if self.over is None or b > self.midnight:
            return work()
        if (what, a, b) not in self.over:
            self.over[what, a, b] = work()
        return self.over[what, a, b]

    def ask(self, about: str, subject: str = "", rooms: Optional[List[str]] = None, doing=None) -> Question:
        return Question(self.x.text, "", about, subject, doing, rooms)

    def note_held(self) -> None:
        """What a house rule kept out of this answer, for the resident's receipt: what would have counted,
        looked up in the full record."""
        seen: set = set()
        for x, a, b in self.looked:
            a = self.asked_from if a == self.first else a
            ids = [i for o in occasions(x, self.loud.memory, max(a, self.now - timedelta(days=USUAL_DAYS + 1)), b, self.now, self.tz) for i in o.events if i not in seen][:300]
            seen.update(ids)
            if ids:
                for r in self.loud.memory.db.execute(f"SELECT * FROM events WHERE id IN ({','.join('?' * len(ids))})", ids):
                    self.loud._held(self.loud.why_not(dict(r)), event=r["id"])

    # -- the shape of an answer

    def nothing(self, hint: bool = True) -> Computed:
        """An agent gets the same words whether it never happened or was held back. The resident also hears when it last did."""
        when = f" {self.label}" if self.label not in ("", "so far", "right now") else ""
        if self.agent:
            return Computed(f"There’s nothing about that{when} in what you’re allowed to see.", data={"times": 0})
        first = self.view.events(None, self.now, limit=1)
        if first and self.end <= parse_iso(first[0]["ts"]):
            return Computed(f"There’s no telling: the record only starts {self.say.at(parse_iso(first[0]['ts']))}.", data={"times": 0})
        what = f"{self.say.who if self.say.who in self.names.values() else self.say.who.lower() if self.say.who != 'Someone' else 'anyone'} {self.say.place}" if self.x.outside else "that"
        text = f"Nothing was seen{' ' + self.say.place if self.x.rooms else ''}{when}." if self.x.about == "anything" else f"The cameras didn’t see {what}{when}." if when else f"The cameras haven’t seen {what} yet."
        before = self.find(self.start - timedelta(days=30), self.start) if hint else []
        if before:
            text += f" The last time was {self.say.at(before[-1].start)}{'' if self.x.outside else self.say.where(before[-1])}."
        return Computed(text + self.dark(), data={"times": 0})

    def nobody(self, text: str) -> str:
        """"Nobody was in view" is only as true as what this agent may see, so it's told that way."""
        return f"As far as you may see, {text[:1].lower()}{text[1:]}" if self.agent else text

    def dark(self) -> str:
        """A camera that's off can't have seen it."""
        if self.agent or self.end < self.now:
            return ""
        off = sorted({t["room"] for t in self.view.now(None, self.now) if not t["online"] and (self.x.rooms is None or t["room"].lower() in self.x.rooms)})
        return f" The camera{'s' if len(off) > 1 else ''} in the {listed(off)} {'are' if len(off) > 1 else 'is'} off or offline." if off else ""

    def result(self, text: str, xs: List[Occasion], **data: Any) -> Computed:
        return Computed(text, times=xs, data={"times": len(xs), **data, "when": [self.row(o) for o in xs[-20:]]}, strip=_strip(xs, self.start, self.end, self.now, self.tz))

    def row(self, o: Occasion) -> Dict[str, Any]:
        out: Dict[str, Any] = {"from": o.start.astimezone(self.tz).strftime("%Y-%m-%d %H:%M"), "room": o.room}
        if o.end is None:
            out["still_going"] = True
        elif o.end > o.start:
            out["to"] = o.end.astimezone(self.tz).strftime("%Y-%m-%d %H:%M")
        if o.count:
            out["people"] = o.count
        return out

    def total(self, xs: List[Occasion]) -> float:
        return total_minutes([Span("", "", o.start, o.end) for o in xs], self.now)

    @property
    def yes(self) -> str:
        return "Yes. " if self.x.yes else ""

    @property
    def lasts(self) -> bool:               # goes on for a while, unlike a doorbell
        return self.x.about in ("people", "activity", "pet", "pet_doing")

    def event(self, o: Occasion, which: str = "") -> str:
        """"The package turned up on the doorstep, on the porch at 11:32 am"."""
        x, s = self.x, self.say
        which, place = f"{which} " if which else "", f", {in_the(o.room)}" if o.room else ""
        if x.about == "thing":
            be = "were" if many(x.subject) else "was"
            return f"The {x.subject} " + (f"{be} {which}gone" + (f" from the {o.words}" if o.words else "") if x.gone else f"{which}turned up {spot(o.words)}".rstrip()) + f"{place} {s.at(o.start)}"
        if x.about == "food":
            return f"There was {which}{say(x.subject)}{place} {s.at(o.start)}"
        if x.about == "sound":
            return f"{SOUND_WORDS.get(x.subject, _cap(x.subject))}{place} {s.at(o.start)}"
        if x.about == "mention":
            return f"A baby or child was {which}noticed{place.removeprefix(',')} {s.day(o.start) + ' ' if s.day(o.start) else ''}{s.span(o.start, o.end)}"
        if x.about == "plant" and x.state == "water":
            return f"{o.words.split(' watered')[0]} was {which}watered {s.at(o.start)}"
        return f"{_cap(o.words)}{'' if x.about in ('plant', 'sensor') else place} {s.at(o.start)}"

    def there(self, o: Occasion) -> str:
        """Who was around when a thing came or went: as close as the cameras get to "who took it"."""
        if not self.x.who or self.x.about != "thing":
            return ""
        a = self.ask("people", rooms=[o.room.lower()])
        n = max((p.count for p in self.find(o.start - timedelta(minutes=2), o.start + timedelta(minutes=2), a)), default=0)
        return f", with {'1 person' if n == 1 else f'{n} people'} there" if n else "" if self.agent else ", with nobody in view"

    def one(self, o: Occasion) -> Computed:
        """A single time: "Someone cooked at 6:09 pm, in the kitchen, for 43 minutes, with 2 people there."."""
        s = self.say
        if not self.lasts:
            return self.result(f"{self.event(o)}{self.there(o)}.", [o])
        text = f"{s.who} {s.did} {s.at(o.start)}{s.where(o)}"
        if o.end is None:
            text += f", and still {'is' if o.minutes(self.now) >= 1 else 'was just now'}"
        elif o.end - o.start >= timedelta(minutes=2):
            text += f", for {duration(o.minutes(self.now))}"
        return self.result(text + (f", with {o.count} people there" if self.x.about == "activity" and o.count > 1 else "") + ".", [o])

    # -- one method per kind of question

    def do_how_long(self) -> Optional[Computed]:
        x, s = self.x, self.say
        xs = self.find()
        if x.when is None and re.search(r"\b(?:has|have|'s|'ve)\b.*\bbeen\b|\bbeen\b.*\bfor\b", x.text.lower().replace("\u2019", "'")):       # "how long has the dog been asleep"
            if xs and xs[-1].end is None:
                o = xs[-1]
                return self.result(f"{_cap(duration(o.minutes(self.now)))}. {s.who} has been {s.doing} {s.span(o.start, None)}{s.where(o)}.", [o], minutes=round(o.minutes(self.now)))
            if not xs:
                self.start = self.now - timedelta(days=31)
                xs = self._back_to()
            who = f"{s.who} isn’t" if x.about in ("pet", "pet_doing") else "Nobody is"
            return self.result(f"{who} {s.doing} right now, as far as the cameras can see." + (f" The last time was {s.spans(xs[-1:])}{s.where(xs[-1])}." if xs else "") + self.dark(), xs[-1:])
        if not xs:
            return self.nothing()
        total = self.total(xs)
        text = f"{s.who} was {s.doing} for {_about(total)} {self.label}".rstrip()
        days = len({s.local(o.start).date() for o in xs})
        if len(xs) == 1:
            text += f", {s.span(xs[0].start, xs[0].end)}{s.where(xs[0])}."
        elif days > 1:
            text += f", {_about(total / days)} a day on the {days} days it happened."
        else:
            top = max(xs, key=lambda o: o.minutes(self.now))
            longest = f"was {s.span(top.start, top.end)}" if top.end else f"began {s.at(top.start)} and is still going"
            text += f", in {len(xs)} stretches. The longest {longest}{s.where(top)}."
        return self.result(text, xs, minutes=round(total))

    def do_how_often(self) -> Optional[Computed]:
        xs, s = self.find(), self.say
        if not xs:
            return self.nothing()
        n = max(1, (s.local(self.end).date() - s.local(self.start).date()).days + 1)
        if len(xs) <= 5 and (n <= 2 or not self.lasts):
            head = f"{_cap(_times(len(xs)))} {self.label}" if not self.lasts else f"{s.who} {s.did} {_times(len(xs))} {self.label}"
            return self.result(f"{head}, {s.list_times(xs)}.", xs)
        a_day = f"about {_times(round(len(xs) / n))} a day" if len(xs) >= n else "less than once a day"
        return self.result((f"{s.who} {s.did} {_times(len(xs))}" if self.lasts else _cap(_times(len(xs)))) + f" {self.label}" + (f", {a_day}." if n > 1 else f", {s.list_times(xs)}."), xs)

    def do_how_many(self) -> Optional[Computed]:
        x, s = self.x, self.say
        if x.about != "people":
            xs = self.find()
            if not xs:
                return self.nothing()
            return self.result(f"{len(xs)} {self.label}, {s.list_times(xs)}.", xs) if x.about in ("thing", "food", "sound") else self.do_how_often()
        xs = sorted((o for r in x.rooms or sorted({c.room.lower() for c in self.view.cameras()}) for o in self.find(x=self.ask("people", rooms=[r]))), key=lambda o: o.start)
        if not xs:
            return self.nothing()
        top = max(xs, key=lambda o: o.count)
        same = [o for o in xs if o.count == top.count]
        text = f"At most {'1 person' if top.count == 1 else f'{top.count} people'} at once {self.label}" + (f", {in_the(top.room) + ' ' if not x.rooms else ''}{s.at(top.start, said=True)}." if len(same) == 1 else ".")
        return self.result(text, _merge(xs, HOME_GAP, per_room=False) if x.rooms is None else xs, most_people=top.count)

    def _back_to(self) -> List[Occasion]:
        """The most recent times, looking further back only while nothing turns up."""
        for days in (2, 8, 31, 400):
            a = max(self.start, self.end - timedelta(days=days))
            xs = self.find(a, self.end)
            if xs or a == self.start:
                return xs
        return []

    def do_last(self) -> Optional[Computed]:
        x, s, xs = self.x, self.say, self._back_to()
        if not xs:
            return self.nothing(hint=False)
        o = xs[-1]
        if not self.lasts:
            text = self.event(o, "last")
        elif o.end is None:
            return self._only(o, f"Right now. {s.who} has been {s.doing} {s.span(o.start, None)}{s.where(o)}.")
        elif x.doing:
            text = f"{s.who} last {s.did} {s.at(o.start)}{s.where(o)}" if x.doing.past else f"{s.who} was last {s.doing} {s.at(o.start)}{s.where(o)}"
            text += f", for {duration(o.minutes(self.now))}" if o.end - o.start >= timedelta(minutes=2) else ""
        else:
            text = f"{s.who} was last seen {s.place + ' ' if s.place else ''}{s.at(o.end)}{s.where(o)}"
        ago = (self.now - (o.end or self.now)).total_seconds() / 60
        return self._only(o, text + "." + (f" That’s {duration(ago) if ago < 48 * 60 else f'{round(ago / 1440)} days'} ago." if ago >= 1 else ""), minutes_ago=round(ago))

    def _only(self, o: Occasion, text: str, **data: Any) -> Computed:
        """An answer about one time: only its own day is drawn."""
        self.start, self.end = o.start, max(o.start + timedelta(minutes=1), o.end or self.now)
        return self.result(text, [o], **data)

    def do_first(self) -> Optional[Computed]:
        s, xs = self.say, self.find()
        if not xs:
            return self.nothing()
        o = xs[0]
        if not self.lasts:
            return self.result(self.event(o, "first") + ".", [o])
        text = f"{s.who} first {s.did}" if self.x.doing and self.x.doing.past else f"{s.who} was first {s.doing}"
        return self.result(f"{text} {s.at(o.start)}{s.where(o)}.", [o])

    def do_ended(self) -> Optional[Computed]:
        """When it was over: "until when did they cook", "when did the dog wake up"."""
        s = self.say
        xs = self.find() if self.x.when else self._back_to()
        if not xs:
            return self.nothing()
        o = xs[-1]
        if o.end is None:
            return self._only(o, f"Not yet. {s.who} has been {s.doing} {s.span(o.start, None)}{s.where(o)}.")
        return self._only(o, f"{s.who} was {s.doing} until {s.time(o.end)}{' ' + s.day(o.end) if s.day(o.end) else ''}{s.where(o)}.")

    def do_when(self) -> Optional[Computed]:
        s, xs = self.say, self.find()
        if not xs:
            return self.nothing()
        if len(xs) == 1:
            return self.one(xs[0])
        if self.x.about == "mention":
            rooms = listed(dict.fromkeys(in_the(o.room) for o in xs))
            return self.result(f"A baby or child was noticed {_times(len(xs))} {self.label}, {rooms}. The last time was {s.day(xs[-1].start) + ' ' if s.day(xs[-1].start) else ''}{s.span(xs[-1].start, xs[-1].end)}, {in_the(xs[-1].room)}.", xs)
        if self.x.about == "thing" and len(xs) <= 3:
            return self.result(" ".join(f"{self.event(o)}{self.there(o)}." for o in xs), xs)
        head = f"{s.who} {s.did} {_times(len(xs))}" if self.lasts else _cap(_times(len(xs)))
        return self.result(f"{head} {self.label}, {s.list_times(xs)}.", xs)

    def do_whether(self) -> Optional[Computed]:
        xs = self.find()
        if not xs:
            return self.nothing()
        c = self.do_when()
        c.text = self.yes + c.text
        return c

    def do_foods(self) -> Optional[Computed]:
        """"What did we have for dinner?": the food that was seen."""
        s, food = self.say, self.ask("food")
        food.hours = self.x.hours
        evs: Dict[Tuple[str, str], List[str]] = {}
        xs = self.find(x=food)
        what = {e["id"]: e["subject"] for e in self.view.events(self.start, self.end, kinds=["food_appeared"], limit=50_000)}
        for o in xs:
            names = evs.setdefault((s.at(o.start), in_the(o.room)), [])
            names += [n for n in [what.get(o.events[0], "")] if n and n not in names]
        if not xs:
            self.x = food
            return self.nothing()
        bits = [f"{listed(n, 6)} {t}" + (f", {room}" if len({r for _, r in evs}) > 1 else "") for (t, room), n in evs.items()]
        rooms = {r for _, r in evs}
        return self.result(_cap(listed(bits, 8)) + (f", {rooms.pop()}" if len(rooms) == 1 else "") + ".", xs, foods=sorted({n for v in evs.values() for n in v}))

    # -- what's usual

    def _past_days(self) -> List[datetime]:
        """The midnights of up to 14 whole days in the record before today, newest first."""
        first = self.view.events(None, self.now, limit=1)
        d0 = self.midnight.date()
        days = [datetime.combine(d0 - timedelta(days=k), datetime.min.time(), self.tz) for k in range(1, USUAL_DAYS + 1)]
        return [d for d in days if first and parse_iso(first[0]["ts"]) < d + timedelta(hours=12)]

    def too_little(self, days: List[datetime]) -> Computed:
        return Computed("There’s too little history in what you’re allowed to see to say what’s usual." if self.agent else "There’s too little history yet to say what’s usual. It takes three full days.", data={"days": len(days)})

    def usual_times(self, x: Question, days: List[datetime]) -> Tuple[List[int], List[Occasion]]:
        """The times of day it happens on most days, in minutes after midnight, and every time it did."""
        xs = self.find(days[-1], self.midnight, x) if self.over is None else [o for d in reversed(days) for o in self.find(d, d + timedelta(days=1), x) if o.start > d]
        groups: List[List[Tuple[int, Any]]] = []
        for m, d in sorted((s.hour * 60 + s.minute, s.date()) for s in (o.start.astimezone(self.tz) for o in xs)):
            if groups and m - groups[-1][-1][0] <= 60:
                groups[-1].append((m, d))
            else:
                groups.append([(m, d)])
        return [round(median(m for m, _ in g)) for g in groups if len({d for _, d in g}) >= max(3, len(days) * 0.6)], xs

    def _clock(self, minutes: int) -> str:
        return clock(self.midnight.replace(tzinfo=None) + timedelta(minutes=round(minutes / 5) * 5))

    def do_usual(self) -> Optional[Computed]:
        x, s, days = self.x, self.say, self._past_days()
        if len(days) < 3:
            return self.too_little(days)
        if x.about == "pet" and not x.rooms:                  # a pet's day: when it eats, sleeps and so on
            found, all_ = [], []
            for d in DOINGS:
                if d.key in DOES:
                    at, xs = self.usual_times(self.ask("pet_doing", x.subject, doing=d), days)
                    if at:
                        found.append((at[0], f"{DOES[d.key]} {'from ' if d.key == 'sleep' else ''}around {listed([self._clock(m) for m in at])}"))
                        all_ += xs
            if found:
                self.start, self.end = days[-1], self.midnight
                return self.result(f"On most days {self.pet_name(x.subject)} {listed([t for _, t in sorted(found)])}. That’s from the last {len(days)} days.", all_, days=len(days))
        at, xs = self.usual_times(x, days)
        if not xs:
            return self.nothing(hint=False)
        self.start, self.end = days[-1], self.midnight
        by_day: Dict[Any, List[Occasion]] = {}
        for o in xs:
            by_day.setdefault(s.local(o.start).date(), []).append(o)
        seen = f"It happened on {len(by_day)} of the last {len(days)} days."
        q = x.text.lower()
        if re.search(r"\bhow (?:long|much time|many hours)\b", q) and self.lasts:
            m = median(self.total(v) for v in by_day.values())
            return self.result(f"Usually {_about(m if m < 20 else round(m / 5) * 5)} a day. {seen}", xs, usual_minutes=round(m), days=len(days))
        if re.search(r"\bhow (?:often|many times)\b", q):
            n = round(median(len(v) for v in by_day.values()))
            return self.result(f"Usually {_times(n)} a day. {seen}", xs, usual_times=n, days=len(days))
        if not at:
            return self.result(f"There’s no usual time. {seen}", xs, days=len(days))
        return self.result(f"Usually around {listed([self._clock(m) for m in at])}. {seen}", xs, usual=[self._clock(m) for m in at], days=len(days))

    def do_compare(self) -> Optional[Computed]:
        """Today so far against the same hours of the last two weeks: "is the dog sleeping more than usual?"."""
        x, s, days = self.x, self.say, self._past_days()
        if x.when is not None and s.local(x.when.start).date() != self.midnight.date():
            return None
        if len(days) < 3:
            return self.too_little(days)
        q, part = x.text.lower(), self.now - self.midnight
        today, past = self.find(self.midnight, self.now), [self.find(d, d + part) for d in days]
        if re.search(r"\b(?:earlier|later)\b", q):
            firsts = [s.local(v[0].start).hour * 60 + s.local(v[0].start).minute for v in past if v]
            if not today or len(firsts) < 3:
                return self.nothing()
            m, u = s.local(today[0].start).hour * 60 + s.local(today[0].start).minute, median(firsts)
            word = "About as usual." if abs(m - u) < 20 else f"{duration(abs(m - u))} {'later' if m > u else 'earlier'} than usual."
            return self.result(f"{_cap(word)} {_cap(self.label or 'today')} it was {s.time(today[0].start)}, and usually it’s around {self._clock(round(u))}.", today, usual=self._clock(round(u)))
        counts = not self.lasts or re.search(r"\boften|times\b", q) or (x.doing is not None and x.doing.key in ("eat", "drink"))
        value = (lambda v: float(len(v))) if counts else self.total
        t, u = value(today), median(value(v) for v in past)
        far = max(1.0, u * 0.3) if counts else max(20.0, u * 0.3)
        verdict = "About as usual." if abs(t - u) < far else "More than usual." if t > u else "Less than usual."
        say_ = (lambda v: _times(round(v)) if round(v) else "not at all") if counts else (lambda v: _about(v) if v >= 1 else "not at all")
        did = s.did if counts else f"was {s.doing}"
        now_text = f"{s.who} {did} {'' if counts or not t else 'for '}{say_(t)} so far today" if t else f"The cameras haven’t seen that today"
        return self.result(f"{verdict} {now_text}. By this time of day it’s usually {say_(u)}, going by the last {len(days)} days.", today, today=round(t), usual=round(u), days=len(days))

    def do_unusual(self) -> Optional[Computed]:
        from .unusual import unusual
        w, env = self.x.when, self
        if w is not None and (w.days > 1 or w.point is not None):
            return None                     # one day at a time
        over = w is not None and self.say.local(w.start).date() != self.midnight.date()
        if over:                            # a day that has passed, against the days before it
            day = self.say.local(w.start).date()
            env = replace(self, now=datetime.combine(day + timedelta(days=1), datetime.min.time(), self.tz) - timedelta(seconds=1))
        days, on = env._past_days(), self.label or "today"
        if len(days) < 3:
            return self.too_little(days)
        xs = unusual(env, days, over)
        if self.x.about == "pet":
            xs = [u for u in xs if u.pet == self.x.subject]
        if not xs:
            than = f"the {len(days)} days before it" if over else f"the last {len(days)} days"
            return Computed(f"Nothing {'stood' if over else 'stands'} out {on}" + (f", compared with {than}." if not self.agent else " in what you’re allowed to see."), data={"unusual": []})
        lines = [u.text for u in xs]
        return Computed(" ".join(f"{t}." for t in lines), times=[u.occasion for u in xs if u.occasion], data={"unusual": lines}, head=f"{_cap(on)}, different from most days", lines=lines)

    # -- one moment

    def do_now(self) -> Optional[Computed]:
        x, s = self.x, self.say
        ids = None if x.rooms is None else [c.id for c in self.loud.cameras() if c.room.lower() in x.rooms]
        states = self.loud.now(ids, self.now)
        on, off = [t for t in states if t["online"]], sorted({t["room"] for t in states if not t["online"]})
        dark = f"The camera{'s' if len(off) > 1 else ''} in the {listed(off)} {'are' if len(off) > 1 else 'is'} off or offline" if off else ""
        if not on:
            return Computed(f"{dark or 'No camera is on'}, so there’s no telling.")
        dark = f" {dark}." if dark else ""
        rooms: Dict[str, Dict[str, Any]] = {}
        for t in on:                        # two cameras in one room see the same people
            r = rooms.setdefault(t["room"], {"room": t["room"], "online": True, "people": None, "doing": [], "pets": [], "things": []})
            if t["presence_shared"] if self.agent else True:
                r["people"] = max(r["people"] or 0, t["people"])
            r["doing"] += [a for a in t["activities"] if a not in r["doing"]]
            r["pets"] += [{"pet": k, "doing": a} for k, a in t["pets"] if k not in {p["pet"] for p in r["pets"]}]
            r["things"] += [(o, l) for o, l in t["objects"] if (o, l) not in r["things"]]
        busy, last = [r for r in rooms.values() if r["people"]], None
        if x.about in ("pet", "pet_doing"):
            here = next(((r, p) for r in rooms.values() for p in r["pets"] if x.subject in ("pet", p["pet"])), None)
            if here is None:
                xs = self.find(self.now - timedelta(days=3), self.now, self.ask("pet", x.subject))
                return Computed(f"{s.who} isn’t {s.doing if not x.doing else 'in view'} right now." + (f" Last seen {s.at(xs[-1].end or self.now)}, {in_the(xs[-1].room)}." if xs else "") + dark, times=xs[-1:])
            r, p = here
            doing = say(p["doing"] or "")
            text = f"{_cap(self.pet_name(p['pet']))} is {in_the(r['room'])}" + (f", {doing}" if doing else "") + "."
            if x.doing:
                text = ("Yes. " if re.search(x.doing.seen, p["doing"] or "") else "Not right now. " if doing else "") + text
            return Computed(text, data={"room": r["room"], "doing": doing})
        if x.about == "activity":
            here = [r for r in rooms.values() if any(re.search(x.doing.seen, d) for d in r["doing"])]
            if here:
                return Computed(f"Yes, {listed([in_the(r['room']) for r in here])}.", data={"room": here[0]["room"]})
            return Computed(("Not that the cameras can see right now." if not self.agent else "There’s nothing about that right now in what you’re allowed to see.") + dark)
        words = now_words(list(rooms.values()), self.names)
        data = {"people": sum(r["people"] or 0 for r in busy)}
        if x.about == "people" and not busy:
            xs = self.find(self.now - timedelta(days=3), self.now, self.ask("people", rooms=x.rooms))
            last = xs[-1] if xs else None
            text = self.nobody(f"Nobody is {s.place or 'in view'} right now.") + (f" Someone was last seen {s.at(last.end or self.now)}, {in_the(last.last or last.room)}." if last else "")
        else:
            text = words["head"] if x.about == "people" else f"{words['head']} {words['rest']}".strip()
        if x.about == "people" and x.pet:       # "is the dog alone?"
            r = next((r for r in rooms.values() if any(p["pet"] == x.pet for p in r["pets"])), None)
            text += f" {_cap(self.pet_name(x.pet))} is {in_the(r['room'])}." if r else "" if self.agent else f" No camera sees {self.pet_name(x.pet)}."
        if x.about == "anything" and x.rooms:
            things = [f"the {o} {spot(l)}".strip() for r in rooms.values() for o, l in r["things"]]
            text += f" Also in view: {listed(things, 6)}." if things else ""
        return Computed(text + dark, times=[last] if last else [], data=data)

    def pet_name(self, kind: str) -> str:
        return self.say.pet(kind)

    def do_where(self) -> Optional[Computed]:
        x, s = self.x, self.say
        if x.about != "thing":
            return self.do_now()
        hits = self.loud.where_is(x.subject)
        there = [h for h in hits if not x.rooms or h["room"].lower() in x.rooms]
        first, hits = ("" if not (x.yes and x.rooms and hits) else "Yes. " if there else "No. "), there or (hits if x.yes else [])
        if not hits:
            return self.nothing() if self.agent else Computed(f"No camera has seen {one(x.subject)}{' ' + s.place if x.rooms else ''}.", data={"found": False})
        h = hits[0]
        be, was = ("are", "were") if many(h["object"]) else ("is", "was")
        t = parse_iso(h["since"]) if h.get("since") else None
        place = ", ".join(filter(None, (spot(h["location"]), in_the(h["room"]))))
        if h["seen_now"]:
            text = f"The {h['object']} {be} {place}" + (f", since {s.at(t).removeprefix('at ')}" if t else "") + "."
        else:
            text = f"The {h['object']} {was} last seen {place}" + (f", {s.at(t)}" if t else "") + "."
            if h.get("last_event") == "object_gone":            # otherwise it may well still be there
                text += f" {'They aren’t' if be == 'are' else 'It isn’t'} in view now."
        return Computed(first + text, times=[Occasion(t, t, h["room"], [h["event_id"]] if h.get("event_id") else [])] if t else [],
                        data={"found": True, "item": h["object"], "room": h["room"], "place": h["location"], "visible_now": h["seen_now"]})

    def do_at(self) -> Optional[Computed]:
        """Who was where at one moment."""
        t, x, s = self.x.when.point, self.x, self.say
        ids = None if x.rooms is None else [c.id for c in self.view.cameras() if c.room.lower() in x.rooms]
        about = "people" if x.about == "anything" else x.about
        self.looked.append((self.ask(about, x.subject, x.rooms, x.doing), t - timedelta(minutes=1), t + timedelta(minutes=1)))
        there = [p for p in spans(self.view, t - timedelta(hours=1), t + timedelta(minutes=1), now=self.now, camera_ids=ids) if p.start <= t and (p.end is None or p.end >= t)]
        people = [p for p in there if p.kind == "people"] if about in ("people", "activity") else []
        pets = [p for p in there if p.kind == "pet" and (x.about == "anything" or x.subject in ("pet", p.subject))] if x.about in ("pet", "pet_doing", "anything") or x.pet else []
        doing = lambda p: listed([a.subject for a in there if a.kind == "activity" and a.room == p.room])  # noqa: E731
        bits = [f"{'1 person was' if p.count == 1 else f'{p.count} people were'} {in_the(p.room)}" + (f", {doing(p)}" if doing(p) else "") for p in people]
        bits += [f"{self.pet_name(p.subject)} was {in_the(p.room)}" + (f", {say(p.doing[-1])}" if p.doing else "") for p in pets]
        if not bits:
            who = s.who if s.who in self.names.values() else s.who.lower() if x.about in ("pet", "pet_doing") else "anyone"
            return self.nothing(hint=False) if self.agent else Computed(f"{_cap(self.label)}, no camera saw {who}{' ' + s.place if x.rooms else ''}.", data={"people": 0})
        return self.result(f"{_cap(self.label)}, {'; '.join(bits)}.", [_of(p) for p in people + pets], people=sum(p.count for p in people))

    def do_thing_at(self) -> Optional[Computed]:
        """Where a thing was at one moment: the last word each camera had on it by then."""
        t, x, s, at = self.x.when.point, self.x, self.say, []
        for off in (0, 5, -5, 10, -10):             # somebody was carrying it at that very minute: a few minutes either side will do
            for c in self.view.cameras():
                if x.rooms and c.room.lower() not in x.rooms:
                    continue
                evs = [e for e in self.view.events(None, min(self.now, t + timedelta(minutes=off, seconds=1)), camera_ids=[c.id], kinds=["object_appeared", "object_moved", "object_gone"],
                                                   limit=400, newest_first=True) if _same_thing(e["subject"], x.subject)]
                if evs and evs[0]["kind"] != "object_gone":
                    at.append(evs[0])
            if at:
                break
        self.looked.append((x, t - timedelta(days=1), t))
        if not at:
            return self.nothing(hint=False) if self.agent else Computed(f"{_cap(self.label)}, no camera saw {one(x.subject)}{' ' + s.place if x.rooms else ''}.", data={"found": False})
        e = max(at, key=lambda e: e["ts"])
        since = parse_iso(e["ts"])
        return Computed(f"{self.yes}{_cap(self.label)}, the {e['subject']} {'were' if many(e['subject']) else 'was'} {', '.join(filter(None, (spot(e['after'] or e['detail'] or ''), in_the(e['room']))))}{f", since {s.at(since).removeprefix('at ')}" if since <= t else ''}.",
                        times=[Occasion(since, since, e["room"], [e["id"]])], data={"found": True, "room": e["room"], "place": e["after"] or e["detail"] or ""})

    # -- nobody home

    def home(self, a: datetime, b: datetime) -> List[Occasion]:
        """When someone was home between two moments."""
        self.looked.append((self.ask("people"), a, b))
        home, self.door = self._once(("home",), a, b, lambda: company(self.view, a, b, self.now))
        return home

    def _gaps(self) -> List[Occasion]:
        """Stretches with nobody home, as far as the cameras can tell."""
        return stretches_between(self.home(self.start, self.end), self.start, self.end, self.now, self.tz)

    def apart(self, gaps: List[Occasion]) -> str:
        """", apart from someone on the porch at 11:00 am": a delivery doesn't mean that anyone was home, but it's said."""
        xs = [d for d in self.door if any(g.start <= d.start <= (g.end or self.now) for g in gaps)]
        return f", apart from someone {listed(sorted({in_the(d.room) for d in xs}))} {self.say.list_times(xs)}" if xs else ""

    def _never_long(self) -> Computed:
        return self.nothing() if self.agent else Computed(f"There was no long stretch with nobody in view {self.label}.", data={"minutes": 0})

    def do_empty(self) -> Optional[Computed]:
        x, s = self.x, self.say
        if x.rooms:                         # a room rather than the home: every stretch without people counts
            used, gaps, t = self.find(), [], self.start
            for o in _merge(used, GAP, per_room=False):
                if o.start - t >= timedelta(minutes=1):
                    gaps.append(Occasion(t, o.start))
                t = max(t, o.end or self.now)
            if self.end - t >= timedelta(minutes=1):
                gaps.append(Occasion(t, None if self.end >= self.now else self.end))
        else:
            gaps = self._gaps()
        if not gaps:
            return self._never_long()
        total, top = self.total(gaps), max(gaps, key=lambda g: g.minutes(self.now))
        text = self.nobody(f"Nobody was {s.place or 'in view'} for {_about(total)} {self.label}") + (f", {s.spans(gaps)}." if len(gaps) <= 3 else f". The longest stretch {'was ' + s.spans([top]) if top.end else 'began ' + s.at(top.start) + ' and is still going'}.")
        text = text[:-1] + (self.apart(gaps) if not x.rooms else "") + "."
        return self.result(text + (self._pet_meanwhile(gaps, x.pet) if x.pet else ""), gaps, minutes=round(total))

    def _pet_meanwhile(self, gaps: List[Occasion], pet: str) -> str:
        """" Biscuit was in the living room 9:00 am to noon (sleeping).", and in short when there's a lot:
        " Biscuit was mostly in the living room, sleeping and waiting."."""
        s, seen = self.say, [(o, min(o.end or self.now, g.end or self.now) - o.start) for g in gaps for o in self._pet_in(g, pet)]
        if not seen:
            return "" if self.agent else f" No camera saw {self.pet_name(pet)} in that time."
        rooms: Dict[str, List[str]] = {}
        in_room, doing = Counter(), Counter()
        for o, t in seen:
            rooms.setdefault(in_the(o.room), []).append(s.span(o.start, o.end) + (f" ({o.words})" if o.words else ""))
            in_room[in_the(o.room)] += t.total_seconds()
            for w in re.split(r", | and ", o.words) if o.words else []:
                doing[w] += t.total_seconds()
        if len(seen) <= 4 and all(s.one_day(o.start) for o, _ in seen):
            where = listed([f"{room} {listed(v)}" for room, v in rooms.items()])
        else:
            all_, (top, most) = sum(in_room.values()), in_room.most_common(1)[0]
            where = (top if len(in_room) == 1 else f"mostly {top}" if most >= .7 * all_ else listed([r for r, _ in in_room.most_common(3)]))
            what = [w for w, t in doing.most_common(2) if t >= .2 * all_]
            where += f", {listed(what)}" if what else ""
        return f" {_cap(self.pet_name(pet))} was {where}."

    def _pet_in(self, g: Occasion, pet: str) -> List[Occasion]:
        return [Occasion(max(o.start, g.start), o.end, o.room, o.events, words=o.words) for o in self.find(g.start, g.end or self.now, self.ask("pet", pet))]

    def do_left_home(self) -> Optional[Computed]:
        gaps, s = self._gaps(), self.say
        if not gaps:
            return self._never_long()
        if len(gaps) > 1:
            return self.result(self.nobody(f"{_cap(_times(len(gaps)))} {self.label}: nobody was in view {s.spans(gaps)}{self.apart(gaps)}."), gaps)
        g = gaps[-1]
        return self.result(f"The last person{' you may know of' if self.agent else ''} was in view until {s.at(g.start).removeprefix('at ')}, {in_the(g.room)}. {self.nobody('Then nobody')} for {duration(g.minutes(self.now))}{self.apart([g])}.", [g])

    def do_came_home(self) -> Optional[Computed]:
        gaps, s = [g for g in self._gaps() if g.end is not None], self.say
        if not gaps:
            return self._never_long()
        g = gaps[-1]
        back = self.find(g.end - timedelta(minutes=1), g.end + timedelta(minutes=5), self.ask("people"))
        return self.result(f"Someone was in view again {s.at(g.end)}{', ' + in_the(back[0].room.split(', ')[0]) if back else ''}, after {duration(g.minutes(self.now))} with nobody{' indoors' if self.apart([g]) else ''}.", [g])

    def do_away(self) -> Optional[Computed]:
        """What happened while nobody was home."""
        x, s, gaps = self.x, self.say, self._gaps()
        if not gaps:
            return self._never_long()
        out = self.nobody((f"Nobody was in view {self.label}, {s.spans(gaps)}" if x.when is None or x.when.days <= 1 else f"Nobody was in view {_times(len(gaps))} {self.label}: {s.spans(gaps)}") + f"{self.apart(gaps)}.")
        if x.about not in ("people", "anything"):       # "did the doorbell ring while we were out?"
            xs = [o for g in gaps for o in self.find(g.start, g.end or self.now)]
            if xs and x.about == "pet" and not x.yes:
                return self._pet_day(out.rstrip("."), xs, gaps)
            if not xs:
                return Computed(f"{out} The cameras didn’t see that in that time." if not self.agent else self.nothing().text, data={"times": 0})
            return self.result(f"{self.yes}{s.who + ' ' + s.did if self.lasts else self.event(xs[-1])}{', ' + s.list_times(xs) if self.lasts else ''}. {out}", xs)
        found = [m for g in gaps for m in moments(self.view, g.start, g.end or self.now, now=self.now) if m["type"] != "visit"]
        found.sort(key=lambda m: m["start"])
        if not found:
            return self.result(f"{out} Nothing else was noticed.", gaps)
        return self._listing(out.rstrip("."), found, 8, gaps)

    def _pet_day(self, head: str, xs: List[Occasion], gaps: Optional[List[Occasion]] = None) -> Computed:
        """Where a pet was and what it did, from its own side."""
        s, shown = self.say, sorted(sorted(xs, key=lambda o: -o.minutes(self.now))[:8], key=lambda o: o.start)
        lines = [f"{s.spans([o])}, {in_the(o.room)}" + (f", {o.words}" if o.words else "") for o in shown]
        times = [Occasion(o.start, o.end, o.room, o.events, words=_cap(w)) for o, w in zip(shown, lines)]
        who = s.who if s.who in self.names.values() else s.who[:1].lower() + s.who[1:]
        c = self.result(f"{head}{'. ' + s.who if gaps else ' ' + who} was seen {'; '.join(lines)}.", xs)
        c.times, c.head, c.lines = times, f"{head}. {s.who} was seen" if gaps else f"{s.who} {self.label}", [_cap(w) for w in lines]
        return c

    def _listing(self, head: str, ms: List[Dict[str, Any]], most: int, gaps: Optional[List[Occasion]] = None) -> Computed:
        """Several moments: a heading and a line for each. The biggest ones, in order."""
        size = lambda m: (m["type"] == "event" and m["kind"] in FOLDS, -((parse_iso(m["end"]) if m["end"] else self.now) - parse_iso(m["start"])).total_seconds())  # noqa: E731
        shown = sorted(sorted(ms, key=size)[:most], key=lambda m: m["start"])
        lines, more = [self.say.told(m) for m in shown], len(ms) - len(shown)
        more_text = f"{more} smaller thing{'s' if more > 1 else ''}" if more else ""
        times = [Occasion(parse_iso(m["start"]), parse_iso(m["end"]) if m["end"] else None, m["room"], m["events"], words=w) for m, w in zip(shown, lines)]
        return Computed(f"{head}: {'. '.join(lines)}." + (f" And {more_text}." if more else ""), times=times, data={"moments": len(ms)}, head=head, lines=lines + ([f"And {more_text}"] if more else []),
                        strip=_strip(gaps, self.start, self.end, self.now, self.tz) if gaps else [])

    def do_tell(self) -> Optional[Computed]:
        """What happened: the visits, the pets and the single things, oldest first."""
        x = self.x
        if x.about not in ("anything", "people", "pet"):
            return self.do_when()
        if x.about == "pet":
            xs = self.find()
            return self._pet_day(_cap(self.label), xs) if xs else self.nothing()
        ids = None if x.rooms is None else [c.id for c in self.view.cameras() if c.room.lower() in x.rooms]
        ms = [m for m in moments(self.view, self.start, self.end, now=self.now, camera_ids=ids) if x.about == "anything" or m["type"] == "visit"]
        self.looked.append((self.ask("people" if x.about == "anything" else x.about, x.subject, x.rooms), self.start, self.end))
        if not ms:
            return self.nothing(hint=False)
        return self._listing(_cap(self.label), ms, 7)


def day_told(view, start: datetime, end: datetime, now: datetime, tz: tzinfo, most: int = 20) -> str:
    """A day in sentences, without a model: who was where and when, what the pets did, and what came and went."""
    s, evs, out = _Say(Question("", "", when=When(start, end, "")), now, tz, {}), {e["id"]: e for e in view.events(start, end, limit=50_000)}, []
    ms = moments(view, start, end, now=now)
    keep = sorted(ms, key=lambda m: m["type"] == "event" and m["kind"] in FOLDS)[:most]
    for m in sorted(keep, key=lambda m: m["start"]):
        went = [evs[i] for i in m["events"] if i in evs] if m["type"] == "visit" else []
        foods = list(dict.fromkeys(e["subject"] for e in went if e["kind"] == "food_appeared"))
        things = [w[:1].lower() + w[1:] for w in dict.fromkeys(event_words(e) for e in went if e["kind"] in ("object_appeared", "object_moved"))]
        extra = [*([f"there was {listed(foods, 5)}"] if foods else []), *things[:3]]
        out.append(s.told(m) + (f" ({'; '.join(extra)})" if extra else ""))
    left = len(ms) - len(keep)
    return ". ".join(out + ([f"And {left} smaller thing{'s' if left > 1 else ''}"] if left else [])) + "."


def facts(c: Computed, now: datetime, tz: tzinfo, names: Optional[Dict[str, str]] = None) -> List[Tuple[int, str]]:
    """The moments an answer rests on, as (event id, words)."""
    s, out = _Say(c.question or Question("", ""), now, tz, names or {}), []
    for o in c.times[-12:]:
        event = o.events[0] if o.events else 0
        if c.lines:
            out.append((event, o.words))
            continue
        when = f"{s.day(o.start).removeprefix('on ') or 'today'}, {s.span(o.start, o.end) if o.end != o.start else s.time(o.start)}"
        what = o.words or (("1 person" if o.count == 1 else f"{o.count} people") if o.count else "")
        out.append((event, _cap(", ".join(filter(None, (when, o.room, what))))))
    return out


__all__ = ["answer", "occasions", "facts", "day_told", "stretches_between", "everyone_out", "not_asleep", "company", "duration", "Computed", "Occasion", "Unshared", "KINDS"]
