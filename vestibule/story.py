"""From single changes to what actually happened: visits, pets and moments.

The timeline stores changes ("1 person arrived", "someone started cooking", "someone stopped cooking",
"everyone left"). People think in visits: two people in the kitchen from 6:10 to 6:52 pm, cooking.
This module turns one into the other. It only reads events, so given a `PolicyView` instead of
`Memory` it tells the story exactly as that agent could put it together.
"""
from __future__ import annotations

import re
from bisect import bisect_right
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from itertools import accumulate
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .memory import parse_iso, utc_iso

PRESENCE = ("arrived", "left", "people_count")
PETS = ("pet_appeared", "pet_left", "pet_activity")
ACTIVITIES = ("activity_started", "activity_stopped")
GAP = timedelta(minutes=3)        # out of view for less than this is the same visit
OUTDOORS = re.compile(r"\b(?:porch|(?:back|front)?yard|garden|patio|balcony|driveway|deck|terrace|doorstep|doorbell|stoop|carport|street|sidewalk|lawn|outdoors?|outside|front (?:door|step|gate))\b", re.I)
GOING = timedelta(minutes=15)     # outdoors this soon after being indoors: on the way out
COMING = timedelta(minutes=45)    # indoors this soon after being outdoors: they came home
STAYING = timedelta(minutes=15)   # outdoors for this long: in the garden, not at the door


@dataclass
class Span:
    """Something that went on for a while in one room."""
    kind: str                     # people, activity, pet
    room: str
    start: datetime
    end: Optional[datetime]       # None: still going on
    subject: str = ""             # the activity or the pet
    count: int = 0                # people: the most in view at once
    doing: List[str] = field(default_factory=list)       # what they (or the pet) were doing, in order
    events: List[int] = field(default_factory=list)      # the changes this came from
    began_before: bool = False    # it was already going on when the window starts
    cameras: List[str] = field(default_factory=list)

    def minutes(self, now: datetime) -> float:
        return max(0.0, ((self.end or now) - self.start).total_seconds() / 60)

    def to_dict(self) -> Dict[str, Any]:
        return {"kind": self.kind, "room": self.room, "start": utc_iso(self.start), "end": utc_iso(self.end) if self.end else None,
                "subject": self.subject, "count": self.count, "doing": self.doing, "events": self.events,
                "began_before": self.began_before}


def _num(v: Any) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def _state_before(mem, cid: str, start: datetime) -> Tuple[int, Dict[str, str]]:
    """People and pets already in view on one camera when the window starts."""
    last = mem.events(None, start, camera_ids=[cid], kinds=PRESENCE, limit=1, newest_first=True)
    people = 0 if not last or last[0]["kind"] == "left" else _num(last[0]["after"])
    pets: Dict[str, str] = {}
    seen = set()
    for e in mem.events(None, start, camera_ids=[cid], kinds=PETS, limit=40, newest_first=True):
        if e["subject"] not in seen:
            seen.add(e["subject"])
            if e["kind"] != "pet_left":
                pets[e["subject"]] = (e["after"] if e["kind"] == "pet_activity" else e["detail"]) or ""
    return people, pets


def spans(mem, start: datetime, end: datetime, *, now: datetime, camera_ids: Optional[Iterable[str]] = None) -> List[Span]:
    """Who and what was in each room between two moments, oldest first. Spans still going on have no end."""
    cams = {c.id: c for c in mem.cameras()}
    ids = [c for c in (camera_ids if camera_ids is not None else cams) if c in cams]
    if not ids:
        return []
    by_cam: Dict[str, List[Dict[str, Any]]] = {c: [] for c in ids}
    for e in mem.events(start, end, camera_ids=ids, kinds=PRESENCE + PETS + ACTIVITIES, limit=100_000):
        by_cam[e["camera_id"]].append(e)
    past = end < now
    states = {s["camera_id"]: s for s in (mem.quiet() if past and hasattr(mem, "quiet") else mem).now(ids, now)}
    out: List[Span] = []
    for cid in ids:
        s = states.get(cid)
        off = parse_iso(s["updated"]) if s and not s["online"] and s["updated"] else None
        out += _camera_spans(by_cam[cid], cams[cid].room, cid, start, end, now, None if past else s, _state_before(mem, cid, start), off)
    out = _same_visit(_merge_cameras([s for s in out if s.kind == "people"])) + \
        _same_visit(_merge_cameras([s for s in out if s.kind == "pet"])) + [s for s in out if s.kind == "activity"]
    doing: Dict[str, List[Span]] = {}
    for s in sorted((s for s in out if s.kind == "activity"), key=lambda s: s.start):
        doing.setdefault(s.room, []).append(s)
    for v in (s for s in out if s.kind == "people"):
        for a in doing.get(v.room, []):
            if a.start <= (v.end or now) and (a.end or now) >= v.start:
                v.events += [i for i in a.events if i not in v.events]
                if a.subject not in v.doing:
                    v.doing.append(a.subject)
    return sorted(out, key=lambda s: (s.start, s.room, s.kind))


def outdoors(room: str) -> bool:
    return OUTDOORS.search(room) is not None


def people_seen(mem, start: datetime, end: datetime, now: datetime) -> Tuple[List[Span], datetime]:
    """The times people were in view, from the last time before `start` on, however long ago that was: after a
    holiday it's weeks. And since when there's a record at all."""
    first, back = mem.events(None, now, limit=1), timedelta(days=1)
    begin = parse_iso(first[0]["ts"]) if first else now
    while True:
        xs = [s for s in spans(mem, start - back, end, now=now) if s.kind == "people"]
        if start - back <= begin or any(s.start < start for s in xs):
            return xs, begin
        back *= 4


def at_home(mem, visits: List[Span], now: datetime, right_then: bool = False) -> Tuple[List[Span], List[Span]]:
    """The times people were in view, in two parts: someone was home, or someone was only at the door. A minute on
    the porch with nobody indoors around then is a delivery or a neighbour, and the dog is still alone.
    `right_then`: each from when that was clear, for what can't look ahead."""
    door = lambda room: outdoors(room) and "balcony" not in room.lower()  # noqa: E731
    if all(door(c.room) for c in mem.cameras()):
        return visits, []              # there's only the door to go by, so everyone counts
    never = datetime.max.replace(tzinfo=timezone.utc)
    home = sorted((v for v in visits if not door(v.room)), key=lambda v: v.start)
    starts, until, passing = [v.start for v in home], list(accumulate((v.end or never for v in home), max)), []
    for v in (v for v in visits if door(v.room)):
        i, end = bisect_right(starts, v.start), v.end or now
        clear = [v.start] if i and until[i - 1] >= v.start - GOING else []
        clear += [v.start + STAYING] if end - v.start >= STAYING else []
        clear += [starts[i]] if i < len(starts) and starts[i] <= (end if right_then else end + COMING) else []
        if not clear:
            passing.append(v)
        else:
            home.append(replace(v, start=min(clear)) if right_then else v)
    return sorted(home, key=lambda v: v.start), passing


def head_counts(mem, visits: List[Span], start: datetime, end: datetime) -> List[List[Tuple[str, int]]]:
    """How many people there were in the course of each visit, as (from, how many). A visit only knows its most."""
    evs, out = {e["id"]: e for e in mem.events(start, end, kinds=PRESENCE, limit=100_000)} if visits else {}, []
    for v in visits:
        seen = {cid: _state_before(mem, cid, start)[0] for cid in v.cameras} if v.began_before else {}      # by each camera in the room
        steps = [(utc_iso(v.start), max(seen.values()))] if any(seen.values()) else []
        for e in sorted((evs[i] for i in v.events if i in evs), key=lambda e: (e["ts"], e["id"])):
            seen[e["camera_id"]] = 0 if e["kind"] == "left" else _num(e["after"])
            n = max(seen.values())
            if n and n != (steps[-1][1] if steps else 0):       # nobody for a moment, in the middle of a visit, is somebody out of view
                steps.append((e["ts"], n))
        out.append(steps or [(utc_iso(v.start), v.count)])
    return out


def pet_doing(mem, start: datetime, end: datetime, *, now: datetime, camera_ids: Optional[Iterable[str]] = None, among: Optional[List[Span]] = None) -> List[Span]:
    """What each pet did and for how long: a span per activity ("the dog, sleeping, 1:10 to 3:40 pm")."""
    pets = [s for s in (spans(mem, start, end, now=now, camera_ids=camera_ids) if among is None else among) if s.kind == "pet"]
    evs = {e["id"]: e for e in mem.events(start, end, camera_ids=camera_ids, kinds=PETS, limit=100_000)} if pets else {}
    out: List[Span] = []
    for s in pets:
        mine = sorted((evs[i] for i in s.events if i in evs), key=lambda e: (e["ts"], e["id"]))
        known = s.began_before and s.doing and not (mine and mine[0]["after"] == s.doing[0])     # what it was already doing
        cur = Span("pet", s.room, s.start, None, s.subject, doing=s.doing[:1] if known else [], began_before=s.began_before, cameras=s.cameras)
        for e in mine:
            what = {"pet_appeared": e["detail"], "pet_activity": e["after"]}.get(e["kind"]) or ""
            if e["kind"] != "pet_left" and cur is not None and what in (cur.doing[:1] or [""]):
                cur.events.append(e["id"])
                continue
            t = parse_iso(e["ts"])
            if cur is not None:
                cur.end = t
                out.append(cur)
            cur = None if e["kind"] == "pet_left" else Span("pet", s.room, t, None, s.subject, doing=[what] if what else [], events=[e["id"]], cameras=s.cameras)
        if cur is not None:
            cur.end = s.end
            out.append(cur)
    # A pet that turned up doing something, and hasn't been seen since: it was doing it then, and it may have
    # gone on for a moment. Never longer than the record says.
    for s in out:
        if s.doing and s.end is not None and s.end <= s.start:
            s.end = s.start + timedelta(seconds=1)
    return [s for s in out if s.doing]


def _camera_spans(evs, room, cid, start, end, now, live, before, off=None) -> List[Span]:
    out: List[Span] = []
    people, pets = before
    visit = Span("people", room, start, None, count=people, began_before=True, cameras=[cid]) if people else None
    acts: Dict[str, Span] = {}
    here = {k: Span("pet", room, start, None, subject=k, doing=[a] if a else [], began_before=True, cameras=[cid]) for k, a in pets.items()}

    times = {e["id"]: parse_iso(e["ts"]) for e in evs}

    def close(s: Optional[Span], t: datetime) -> None:
        if s is not None:
            s.end = t
            out.append(s)

    def last_word(s: Span) -> datetime:          # someone doing something is also a word about their visit
        doing = [times[e["id"]] for e in evs if e["kind"] in ACTIVITIES and times[e["id"]] >= s.start and s is visit] if s.kind == "people" else []
        return max([s.start, *(times[i] for i in s.events if i in times), *(t for t in doing if t <= upto[0])])

    upto = [start]                               # how far the reading below has got
    # Something that begins again had ended, even if nobody said so (the camera was off for it, or a house rule
    # keeps the end from this agent). Then the first time is known only up to the last word about it.
    for e in evs:
        t, k = times[e["id"]], e["kind"]
        if k in ("arrived", "people_count"):
            n = _num(e["after"])
            if k == "arrived" and visit is not None:
                last = last_word(visit)
                for a in acts.values():
                    close(a, last)
                close(visit, last)
                visit, acts = None, {}
            if visit is None and n:
                visit = Span("people", room, t, None, count=n, cameras=[cid])
            if visit is not None:
                visit.count = max(visit.count, n)
                visit.events.append(e["id"])
        elif k == "left":
            if visit is not None:
                visit.events.append(e["id"])
            close(visit, t)
            visit = None
            for a in acts.values():          # an empty room ends what people were doing in it
                close(a, t)
            acts = {}
        elif k == "activity_started":
            if e["subject"] not in acts:
                acts[e["subject"]] = Span("activity", room, t, None, subject=e["subject"], events=[e["id"]], cameras=[cid])
        elif k == "activity_stopped":
            a = acts.pop(e["subject"], None)
            if a is not None:
                a.events.append(e["id"])
                close(a, t)
        elif k == "pet_appeared":
            if e["subject"] in here:
                old = here.pop(e["subject"])
                close(old, last_word(old))
            if e["subject"] not in here:
                here[e["subject"]] = Span("pet", room, t, None, subject=e["subject"], cameras=[cid],
                                          doing=[e["detail"]] if e["detail"] else [])
            here[e["subject"]].events.append(e["id"])
        elif k == "pet_activity":
            p = here.get(e["subject"])
            if p is None:
                p = here[e["subject"]] = Span("pet", room, t, None, subject=e["subject"], cameras=[cid])
            p.events.append(e["id"])
            if e["after"] and e["after"] not in p.doing:
                p.doing.append(e["after"])
        elif k == "pet_left":
            p = here.pop(e["subject"], None)
            if p is not None:
                p.events.append(e["id"])
                close(p, t)
        upto[0] = t
    # What's left open: still going on if the camera is watching; otherwise it's known only up to its last word.
    stop: Optional[datetime] = end if end < now else None
    if off is not None:                          # it went off then, so it can't have seen anyone go
        stop = max(start, min(end, now, off))
    # And if the camera doesn't see it any more, its end wasn't recorded (or this agent isn't told of it): then it's
    # known only up to the last word about it, not "still there".
    seen = None if stop is not None or live is None else {"people": {""} if live["people"] else set(), "activity": set(live["activities"]), "pet": {k for k, _ in live["pets"]}}
    ended = last_word(visit) if visit is not None and seen is not None and not seen["people"] else None
    for s in [visit, *acts.values(), *here.values()]:
        if s is not None:
            s.end = None if stop is None else max(stop, s.start)
            if seen is not None and s.subject not in seen[s.kind]:
                s.end = ended if ended is not None and s.kind != "pet" else last_word(s)
            out.append(s)
    return out


def _join(a: Span, b: Span) -> None:
    a.end = None if a.end is None or b.end is None else max(a.end, b.end)
    a.count = max(a.count, b.count)
    a.doing += [d for d in b.doing if d not in a.doing]
    a.events += [i for i in b.events if i not in a.events]
    a.cameras += [c for c in b.cameras if c not in a.cameras]


def _merge_cameras(xs: List[Span]) -> List[Span]:
    """Two cameras in one room see the same people: overlapping visits are one visit."""
    out: List[Span] = []
    for s in sorted(xs, key=lambda s: s.start):
        prev = next((p for p in reversed(out) if p.room == s.room and p.subject == s.subject), None)
        if prev is not None and (prev.end is None or s.start <= prev.end) and set(prev.cameras) != set(s.cameras):
            _join(prev, s)
        else:
            out.append(s)
    return out


def _same_visit(xs: List[Span]) -> List[Span]:
    """Out of view for a moment (behind a door, bending down) isn't leaving."""
    out: List[Span] = []
    for s in xs:
        prev = next((p for p in reversed(out) if p.room == s.room and p.subject == s.subject), None)
        if prev is not None and prev.end is not None and s.start - prev.end <= GAP:
            _join(prev, s)
        else:
            out.append(s)
    return out


def total_minutes(xs: Iterable[Span], now: datetime) -> float:
    """Minutes covered by at least one span (overlaps between rooms count once)."""
    ivs = sorted((s.start, s.end or now) for s in xs)
    total, cur = timedelta(), None
    for a, b in ivs:
        if cur is None or a > cur[1]:
            if cur is not None:
                total += cur[1] - cur[0]
            cur = [a, b]
        else:
            cur[1] = max(cur[1], b)
    return ((total + (cur[1] - cur[0])) if cur else total).total_seconds() / 60


def subtract(xs: Iterable[Span], ys: Iterable[Span], now: datetime) -> List[Tuple[datetime, datetime]]:
    """The parts of xs during which none of ys was going on ("the dog, while nobody was home")."""
    out = []
    cuts = sorted((y.start, y.end or now) for y in ys)
    for x in xs:
        a, end = x.start, x.end or now
        for c, d in cuts:
            if d <= a or c >= end:
                continue
            if c > a:
                out.append((a, c))
            a = max(a, d)
        if a < end:
            out.append((a, end))
    return out


# ---------------------------------------------------------------------------- moments

NUMBERS = ("no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")


def people_words(n: int) -> str:
    return "Nobody" if n == 0 else "1 person" if n == 1 else f"{n} people"


def say(text: str) -> str:
    """The model's short notes, as a person would say them."""
    text = re.sub(r"\b(tv|dvd|vr)\b", lambda m: m.group(1).upper(), text or "")
    return "lying down" if text == "lying" else text


_IN = {"drawer", "basket", "sink", "bowl", "bag", "box", "closet", "cupboard", "cabinet", "fridge", "refrigerator", "bin", "crib", "corner", "area", "oven", "microwave", "wardrobe"}
_BY = {"door", "doorway", "window", "entrance", "entry", "stairs", "fireplace", "gate"}
_ON_ROOMS = {"porch", "front porch", "balcony", "patio", "deck", "terrace", "stairs", "landing", "driveway"}
SOUND_WORDS = {"doorbell": "The doorbell rang", "baby_crying": "A baby was crying", "dog_bark": "A dog barked", "smoke_alarm": "The smoke alarm went off", "glass_breaking": "Glass broke"}


def spot(place: str) -> str:
    """Where a thing is, as a person would say it: "on the counter", "in the sink", "by the door"."""
    if not place or re.match(r"(?:on|in|at|by|near|under|behind|next to|beside|inside)\b", place):
        return place or ""
    last = re.sub(r"\s*\(.*\)$", "", place).split(" of ")[0].split()[-1:]
    return f"{'in' if last and last[0] in _IN else 'by' if last and last[0] in _BY else 'on'} the {place}"


def in_the(room: str) -> str:
    """"in the kitchen", "on the porch"."""
    return f"{'on' if room.lower() in _ON_ROOMS else 'in'} the {room}" if room else ""


def many(name: str) -> bool:
    return name.endswith("s") and not name.endswith("ss")


_NO_ONE = re.compile(r"(?:jewel(?:le)?ry|money|cash|mail|post|food|water|medicine|medication|laundry|clothing|furniture|luggage|equipment)$")


def one(name: str) -> str:
    """"an umbrella", "a wallet", "any keys", "any mail"."""
    return f"any {name}" if many(name) or _NO_ONE.search(name) else f"{'an' if name[:1] in 'aeiou' else 'a'} {name}"


def _some(food: str) -> str:
    """"a sandwich", "an apple", and just "pasta"."""
    one = re.search(r"\b(?:sandwich|(?:ham|cheese)?burger|salad|banana|apple|orange|pear|peach|mango|avocado|egg|bagel|burrito|wrap|muffin|cupcake|croissant|cookie|cake|pie|omelet(?:te)?|pancake|waffle|donut|doughnut|taco|hot ?dog|steak|smoothie|roast|casserole|quiche)$", food)
    return f"{'an' if food[0] in 'aeio' else 'a'} {food}" if one else food


def event_words(e: Dict[str, Any]) -> str:
    """A single change in a person's words. The record keeps its own ("package appeared at table")."""
    kind, what, be = e["kind"], say(e["subject"]), "were" if many(e["subject"]) else "was"
    at, was = spot(e["after"] or e["detail"] or ""), spot(e["before"] or "")
    text = {"object_appeared": f"The {what} turned up {at}", "object_moved": f"The {what} moved from {was.split(' ', 1)[-1] if was else 'somewhere'} to {at.split(' ', 1)[-1] if at else 'somewhere'}",
            "object_gone": f"The {what} {be} gone" + (f" from {was.split(' ', 1)[-1]}" if was else ""), "food_appeared": f"There {'were' if many(e['subject']) else 'was'} {_some(what)}", "food_gone": f"The {what} {be} gone",
            "sound_detected": SOUND_WORDS.get(e["subject"], "")}.get(kind) or say(e["text"])
    return (text[:1].upper() + text[1:]).strip()


def listed(xs: Iterable[str], most: int = 4, more: str = "things") -> str:
    """"cooking, eating and washing up". Long lists end in "and 3 more things"."""
    xs = [say(x) for x in xs if x]
    if len(xs) > most:
        xs = xs[:most - 1] + [f"{len(xs) - most + 1} more {more}"]
    return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + (" and " + xs[-1] if xs else "")


def visit_words(s: Span) -> str:
    who = s.subject.capitalize() if s.kind == "pet" else people_words(s.count)
    doing = listed(s.doing)
    return f"{who} {doing}" if doing else who


def now_words(rooms: List[Dict[str, Any]], names: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """What's going on right now, as one or two sentences: {"head", "rest"}.

    `rooms` are dicts with room, online, people, doing and pets ({"pet", "doing"}). `names` gives the
    household's own names for its pets, for the resident's eyes only."""
    names = names or {}
    on = [r for r in rooms if r.get("online")]
    if not on and any(r.get("looking") for r in rooms):
        first = not any(r.get("updated") for r in rooms)
        return {"head": f"{'The first' if first else 'A new'} picture is in.", "rest": "Your model is looking at it. That can take a minute."}
    if not on:
        return {"head": "No camera is sending pictures.", "rest": ""}
    busy = [r for r in on if r["people"]]
    num = lambda n: NUMBERS[n] if n < len(NUMBERS) else str(n)  # noqa: E731
    if not busy:      # None means it isn't known, which is not the same as nobody
        head = "Nobody’s in view." if any(r["people"] is not None for r in on) else ""
    elif len(busy) == 1:
        r = busy[0]
        who = "Someone is" if r["people"] == 1 else f"{num(r['people']).capitalize()} people are"
        head = f"{who} {in_the(r['room'])}" + (f", {listed(r['doing'], 3)}" if r["doing"] else "") + "."
    else:
        first, *more = busy
        head = f"{num(first['people']).capitalize()} {'person is' if first['people'] == 1 else 'people are'} {in_the(first['room'])}"
        parts = [f"{num(r['people'])} {in_the(r['room'])}" for r in more]
        head += (", " + ", ".join(parts[:-1]) if len(parts) > 1 else "") + f" and {parts[-1]}."
    rest = []
    if len(busy) > 1:
        rest += [f"{in_the(r['room']).capitalize()}: {listed(r['doing'], 3)}." for r in busy if r["doing"]]
    for r in on:
        for p in r["pets"]:
            name = names.get(p["pet"]) or f"The {p['pet']}"
            place = "with them" if r in busy and (r["people"] or 0) > 1 and len(busy) == 1 else "there too" if r in busy and len(busy) == 1 else in_the(r["room"])
            rest.append(f"{name} is {place}" + (f", {say(p['doing'])}" if p.get("doing") else "") + ".")
    if not head:
        head = rest.pop(0) if rest else "It can’t tell anything right now."
    return {"head": head, "rest": " ".join(rest)}


FOLDS = ("object_appeared", "object_moved", "object_gone", "food_appeared", "food_gone")
NEAR = timedelta(minutes=2)


def moments(mem, start: datetime, end: datetime, *, now: datetime, camera_ids: Optional[Iterable[str]] = None) -> List[Dict[str, Any]]:
    """The day as a person would tell it, newest first: visits, pets, and what happened when nobody was there.

    A pet that was with people the whole time, and things put down or picked up while they were there, are
    part of that visit. Each moment keeps the ids of the changes behind it, so the app can open it up."""
    ids = list(camera_ids) if camera_ids is not None else None
    ss = [s for s in spans(mem, start, end, now=now, camera_ids=ids) if s.kind in ("people", "pet")]
    visits = [s for s in ss if s.kind == "people"]
    company: Dict[int, List[str]] = {}

    def during(room: str, a: datetime, b: datetime) -> Optional[Span]:
        return next((v for v in visits if v.room == room and a >= v.start - NEAR and b <= (v.end or now) + NEAR), None)

    alone = []
    for s in ss:
        v = during(s.room, s.start, s.end or now) if s.kind == "pet" else None
        if v is None:
            alone.append(s)
            continue
        v.events += [i for i in s.events if i not in v.events]
        if s.subject not in company.setdefault(id(v), []):
            company[id(v)].append(s.subject)
    used = {i for s in ss for i in s.events}
    single = []
    for e in mem.events(start, end, camera_ids=ids, limit=100_000):
        if e["id"] in used:
            continue
        t = parse_iso(e["ts"])
        v = during(e["room"], t, t) if e["kind"] in FOLDS else None
        if v is not None:
            v.events.append(e["id"])
        else:
            single.append({"type": "event", "room": e["room"], "start": e["ts"], "end": e["ts"], "began_before": False, "count": 0, "pet": "",
                           "with": [], "text": event_words(e), "kind": e["kind"], "events": [e["id"]]})
    out = [{"type": "visit" if s.kind == "people" else "pet", "room": s.room, "start": utc_iso(s.start), "end": utc_iso(s.end) if s.end else None,
            "began_before": s.began_before, "count": s.count, "pet": s.subject if s.kind == "pet" else "", "with": company.get(id(s), []),
            "text": visit_words(s), "events": sorted(s.events)} for s in alone]
    return sorted(out + single, key=lambda m: (m["start"], m["events"][:1]), reverse=True)


def lanes(mem, start: datetime, end: datetime, *, now: datetime) -> List[Dict[str, Any]]:
    """One lane per room for the day view: people, what they did, pets, and single moments as points.

    `steps` says how a visit went: [from, how many people], and for a pet [from, what it was doing]."""
    rooms: Dict[str, Dict[str, Any]] = {}
    for c in mem.cameras():
        rooms.setdefault(c.room, {"room": c.room, "cameras": [], "people": [], "activities": [], "pets": [], "points": []})["cameras"].append(c.id)
    all_ = spans(mem, start, end, now=now)
    visits, doing = [s for s in all_ if s.kind == "people"], pet_doing(mem, start, end, now=now, among=all_)
    steps = {id(s): n for s, n in zip(visits, head_counts(mem, visits, start, end))}
    for s in all_:
        row = s.to_dict()
        if s.kind == "pet":
            row["steps"], mine = [], [d for d in doing if d.room == s.room and d.subject == s.subject and d.start >= s.start and (s.end is None or d.start <= s.end)]
            for d, then in zip(mine, [*mine[1:], None]):
                row["steps"].append((utc_iso(d.start), d.doing[0]))
                if d.end and d.end != s.end and (then is None or then.start > d.end):      # it stopped, and what it did next isn't known
                    row["steps"].append((utc_iso(d.end), ""))
        elif s.kind == "people":
            row["steps"] = steps[id(s)]
        rooms[s.room][{"people": "people", "activity": "activities", "pet": "pets"}[s.kind]].append(row)
    for e in mem.events(start, end, limit=100_000):
        if e["kind"] not in PRESENCE + PETS + ACTIVITIES and e["room"] in rooms:
            rooms[e["room"]]["points"].append({"ts": e["ts"], "kind": e["kind"], "text": event_words(e), "id": e["id"]})
    return list(rooms.values())
