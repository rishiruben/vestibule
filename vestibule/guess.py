"""What an agent could work out by itself.

You can keep it from an agent whether anyone is home, and still tell it when dinner is on the table and when
the keys move. Put together, that may say the same thing. This measures it on the home's own record: over the
last two weeks, when nobody was in view, how much of that could the agent have worked out from what it's told?

It's simple enough to check by hand:
- A kind of thing is a sign of people if someone was in view nearly every time it happened ("the dog eats").
  A few are the opposite: they happen when nobody is ("the dog waits by the door").
- A long quiet spell between signs may mean that everyone is out. The agent gets two ways to decide, and the
  better one counts: any spell longer than so many minutes, or what similar spells on the other days turned
  out to be (the same kind of last sign, around the same time, about as long).
- That is laid next to when nobody really was in view, in minutes: worked out, missed, and wrong.

The second way takes someone who knows a few days on which you were out. Many agents do: they read your
calendar. A check like this should be too careful rather than too kind. It still only looks at when things
happen, not at what they mean: a suitcase in the hall says more than this can measure.

It's about the agent's lasting access, not about what it saw so far: it can ask every hour and keep notes, so
how far back it may look makes no difference. Nothing of this is ever sent to an agent.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, tzinfo
from itertools import combinations
from typing import Any, Dict, FrozenSet, Iterable, List, Optional, Sequence, Tuple

from .answers import HOME_GAP, Occasion, _merge, _of, _strip, stretches_between
from .memory import parse_iso, utc_iso
from .policy import EVENT_KIND, KINDS, Grant, PolicyView
from .story import SOUND_WORDS, say, spans

DAYS = 14
FEWEST_DAYS, FEWEST_MINUTES = 3, 120         # less than this and there's no telling yet
WHILES = (45, 60, 90, 120, 180, 240, 300)    # minutes without a sign
ALIKE_START, ALIKE_LENGTH = timedelta(minutes=100), 1.4
NEAR = timedelta(minutes=10)
SURE = 0.9
ENOUGH = 3                                   # times, before anything counts as a pattern
Interval = Tuple[datetime, datetime]
KIND_NAMES = {"presence": "who’s there", "activities": "what people do", "pets": "pets", "objects": "things", "food": "meals", "workouts": "workouts",
              "audio": "sounds", "sensors": "Home Assistant sensors", "plants": "plants", "pictures": "pictures"}


@dataclass
class Sign:
    kind: str
    what: str                     # "Things", "The dog"
    did: str                      # "moved", "was eating"
    n: int
    home: int                     # how many of those times someone was in view
    times: List[Interval] = field(default_factory=list)       # some last: from "arrived" to "left"

    @property
    def away(self) -> bool:       # it happens when nobody is home
        return self.home <= self.n * (1 - SURE)


@dataclass
class Guess:
    state: str                    # knows | yes | partly | no | early | nothing
    days: int = 0
    out: int = 0                  # minutes nobody was in view
    told: int = 0                 # of those, how many it could have worked out
    wrong: int = 0                # minutes it would have been wrong about
    signs: List[Dict[str, Any]] = field(default_factory=list)       # what gives it away, per kind, the most telling first
    stop: List[str] = field(default_factory=list)                   # the fewest kinds to stop sharing so it can't tell any more
    rows: List[Dict[str, Any]] = field(default_factory=list)        # a row per day: really out, and what it could tell

    def to_dict(self) -> Dict[str, Any]:
        return {**self.__dict__, "answer": self.answer, "text": self.text}

    @property
    def answer(self) -> str:
        return {"knows": "Yes", "yes": "Yes, mostly", "partly": "Sometimes", "no": "No", "early": "Too early to say", "nothing": "No"}[self.state]

    @property
    def text(self) -> str:
        if self.state == "nothing":
            return "It isn’t told anything that could give it away."
        if self.state == "early":
            return "This is measured on your own home, and it takes a few days on which nobody was home for a while."
        nobody = f"Nobody was in view for {_hours(self.out)} in the last {self.days} days."
        if self.state == "knows":
            return f"You share who’s there with it. {nobody} It could have known about {self._of_those(self.told)}."
        if self.state == "no":
            return f"{nobody} From what it’s told, it couldn’t have worked out when."
        wrong = f", and been wrong for {_hours(self.wrong)}" if self.wrong >= 30 else ", and hardly ever been wrong"
        return f"{nobody} From what it’s told, it could have worked out {self._of_those(self.told)}{wrong}."


    def _of_those(self, minutes: int) -> str:
        return f"{round(minutes / 60)} of those" if minutes >= 60 else "less than an hour of that"


def _hours(minutes: float) -> str:
    n = round(minutes / 60)
    return f"{n} hour{'' if n == 1 else 's'}" if n else "less than an hour"


# ---------------------------------------------------------------------------- the pieces

def _overlap(xs: Sequence[Interval], ys: Sequence[Interval]) -> float:
    return sum(max(0.0, (min(b, d) - max(a, c)).total_seconds()) for a, b in xs for c, d in ys) / 60


def _minutes(xs: Sequence[Interval]) -> float:
    return sum((b - a).total_seconds() for a, b in xs) / 60


def _pattern_of(e: Dict[str, Any]) -> Tuple[str, str, str, str]:
    """(kind, key, who or what, did what) of one change. Changes with the same key are counted together."""
    kind, ek, subject = EVENT_KIND.get(e["kind"], "objects"), e["kind"], e["subject"]
    if kind == "objects":
        return kind, ek, "Things", {"object_appeared": "turned up", "object_moved": "moved", "object_gone": "went away"}[ek]
    if kind == "food":
        return kind, ek, "Food", "turned up" if ek == "food_appeared" else "went away"
    if kind == "pets":
        doing = say((e["after"] or e["detail"] or "").split(",")[0].strip())
        did = "left the room" if ek == "pet_left" else f"was {doing}" if doing else "came in"
        return kind, f"{subject} {did}", f"The {subject}", did
    if kind == "plants":
        return kind, ek, "Plants", "were watered" if ek == "plant_watered" else "needed something"
    text = SOUND_WORDS.get(subject, say(e["text"])) if kind == "audio" else say(e["text"])
    return kind, text, text[:1].upper() + text[1:], ""


class Guesser:
    """One home, its last two weeks, and any number of agents to try against them."""

    def __init__(self, memory, boundaries, now: datetime, tz: tzinfo):
        self.memory, self.boundaries, self.now, self.tz = memory, boundaries, now, tz
        midnight = datetime.combine(now.astimezone(tz).date(), datetime.min.time(), tz)
        first = memory.events(None, now, kinds=[k for k, v in EVENT_KIND.items() if v not in ("plants", "sensors")], limit=1)      # since the cameras are on
        begun = parse_iso(first[0]["ts"]) if first else now
        self.start = max(midnight - timedelta(days=DAYS - 1), begun)
        self.days = (now.astimezone(tz).date() - self.start.astimezone(tz).date()).days + 1
        self.home = _merge([_of(s) for s in spans(memory, self.start, now, now=now) if s.kind == "people"], HOME_GAP, per_room=False)
        self.out = self._cut(stretches_between(self.home, self.start, now, now, tz))

    def _cut(self, xs: Iterable[Occasion]) -> List[Interval]:
        return [(o.start, o.end or self.now) for o in xs]

    def someone(self, t: datetime) -> bool:
        return any(o.start - NEAR <= t <= (o.end or self.now) + NEAR for o in self.home)

    # -- what it's told

    def signs(self, grant: Grant, pictures: Sequence[str] = ()) -> List[Sign]:
        if grant.detail == "aggregate":            # it can only ask whether anyone is home
            grant = replace(grant, access={c: k & {"presence"} for c, k in (grant.access or {}).items()})
        view = PolicyView(self.memory, replace(grant, history_hours=None, extras=[]), self.now, self.boundaries.share_filter()).quiet()
        found: Dict[Tuple[str, str], Sign] = {}

        def add(kind: str, key: str, what: str, did: str, t: datetime, until: Optional[datetime] = None) -> None:
            s = found.setdefault((kind, key), Sign(kind, what, did, 0, 0))
            s.n, s.home = s.n + 1, s.home + self.someone(t)
            s.times.append((t, max(t, until or t)))

        for e in view.events(self.start, self.now, kinds=[k for k, v in EVENT_KIND.items() if v not in ("presence", "activities")], limit=200_000):
            add(*_pattern_of(e), parse_iso(e["ts"]))
        for x in spans(view, self.start, self.now, now=self.now):          # these say how long, too
            if x.kind == "people":
                add("presence", "people", "Someone", "was seen", x.start, x.end or self.now)
            elif x.kind == "activity":
                add("activities", "doing", "Someone", "was doing something", x.start, x.end or self.now)
        seen = {c.id for c in view.cameras()}
        if "workouts" in view.grant.kinds and not view.presence_hidden:
            for r in self._workouts():
                if view.grant.allows(r["camera_id"] or "*", "workouts") and (not r["camera_id"] or r["camera_id"] in seen):
                    add("workouts", "set", "Someone", "worked out", parse_iso(r["started"]))
        # A blurred picture still shows that someone is there.
        for e in self.memory.events(self.start, self.now, kinds=["arrived", "left", "people_count"], camera_ids=[c for c in pictures if c in seen], limit=50_000) if pictures else []:
            if not view.why_not({**e, "kind": "object_moved"}).startswith("rule:"):
                add("pictures", "people", "Someone", "was in a picture", parse_iso(e["ts"]))
        return [s for s in found.values() if s.n >= ENOUGH and (s.home >= s.n * SURE or s.away)]

    def _workouts(self) -> List[Any]:
        if not self.memory.db.execute("SELECT 1 FROM sqlite_master WHERE name='workout_sets'").fetchone():
            return []
        return self.memory.db.execute("SELECT camera_id, started FROM workout_sets WHERE started >= ?", (utc_iso(self.start),)).fetchall()

    # -- what it makes of that

    def guess(self, signs: Sequence[Sign]) -> Tuple[float, float, List[Interval]]:
        """(minutes it's right that everyone is out, minutes it's wrong, when it thinks so)."""
        marks = _merge([Occasion(a, b, words=f"{s.what} {s.did}") for s in signs if not s.away for a, b in s.times], timedelta(0), per_room=False)
        if not marks:
            return 0.0, 0.0, []
        nobody = [a for s in signs if s.away for a, _ in s.times]
        last = {m.end: m.words for m in marks}
        quiet = self._cut(stretches_between(marks, self.start, self.now, self.now, self.tz, timedelta(minutes=WHILES[0])))
        told_so = [any(a <= t <= b for t in nobody) for a, b in quiet]                # a sign that nobody is home came in it
        tries = [[x for x, sure in zip(quiet, told_so) if sure or x[1] - x[0] >= timedelta(minutes=least)] for least in WHILES]
        tries.append([x for i, (x, sure) in enumerate(zip(quiet, told_so)) if sure or self._as_before(i, quiet, last)])
        best: Tuple[float, float, List[Interval]] = (0.0, 0.0, [])
        for xs in tries:
            right = _overlap(xs, self.out)
            wrong = _minutes(xs) - right
            if self._worth(right, wrong) > self._worth(*best[:2]):
                best = (right, wrong, xs)
        return best

    @staticmethod
    def _worth(right: float, wrong: float) -> float:
        """How good a guess is. "They're always out" is right about every hour you're out, and no use at all,
        so an hour wrong costs two hours right."""
        return right - 2 * wrong

    def _as_before(self, i: int, quiet: List[Interval], last: Dict[datetime, str]) -> bool:
        """Whether quiet spells like this one, on other days, mostly turned out to be everyone being out."""
        a, b = quiet[i]
        of_day = lambda t: timedelta(hours=t.astimezone(self.tz).hour, minutes=t.astimezone(self.tz).minute)  # noqa: E731
        alike = [x for j, x in enumerate(quiet) if j != i and x[0].astimezone(self.tz).date() != a.astimezone(self.tz).date() and last.get(x[0]) == last.get(a)
                 and abs(of_day(x[0]) - of_day(a)) <= ALIKE_START and max((x[1] - x[0]) / (b - a), (b - a) / (x[1] - x[0])) <= ALIKE_LENGTH]
        return bool(alike) and _overlap(alike, self.out) >= 0.5 * _minutes(alike)

    @staticmethod
    def _state(told: float, out: float) -> str:
        return "yes" if told >= 0.5 * out else "partly" if told >= 0.15 * out else "no"

    def run(self, grant: Grant, pictures: Sequence[str] = ()) -> Guess:
        signs, out = self.signs(grant, pictures), _minutes(self.out)
        if not signs and not (grant.at(self.now).kinds or pictures):
            return Guess("nothing", self.days)
        if self.days < FEWEST_DAYS or out < FEWEST_MINUTES:
            return Guess("early", self.days, round(out))
        kinds = [k for k in (*KINDS, "pictures") if any(s.kind == k for s in signs)]
        tries = self._tries(signs, kinds)
        told, wrong, xs = self._best(tries)
        state = self._state(told, out)
        g = Guess(state, self.days, round(out), round(told), round(wrong))
        g.rows = [{**r, "told": t["bars"]} for r, t in zip(self._rows(self.out), self._rows(xs))]
        if state == "no":
            return g
        left = {k: self._best(tries, {k}) for k in kinds}
        for k in sorted(kinds, key=lambda k: self._worth(*left[k][:2])):
            t, w, _ = left[k]
            without = "it couldn’t tell" if self._state(t, out) == "no" else "no difference" if t >= 0.9 * told else f"{_hours(t)} instead of {_hours(told)}"
            g.signs.append({"kind": k, "name": KIND_NAMES[k], "words": self._words([s for s in signs if s.kind == k]),
                            "without": {"told": round(t), "wrong": round(w), "state": self._state(t, out), "text": without}})
        g.stop = self._fewest(tries, kinds, out)
        if any(s.kind == "presence" for s in signs):
            g.state = "knows"
        return g

    def _rows(self, xs: List[Interval]) -> List[Dict[str, Any]]:
        return _strip([Occasion(a, b) for a, b in xs], self.start, self.now, self.now, self.tz)

    def _tries(self, signs: Sequence[Sign], kinds: List[str]) -> Dict[FrozenSet[str], Tuple[float, float, List[Interval]]]:
        """What it makes of everything it's told, and of parts of it: a good guesser ignores what only confuses it."""
        n = len(kinds)
        sizes = range(1, n + 1) if n <= 5 else sorted({1, 2, n - 2, n - 1, n})
        return {frozenset(some): self.guess([s for s in signs if s.kind in some]) for size in sizes for some in combinations(kinds, size)}

    @staticmethod
    def _best(tries: Dict[FrozenSet[str], Tuple[float, float, List[Interval]]], without: Iterable[str] = ()) -> Tuple[float, float, List[Interval]]:
        return max((v for some, v in tries.items() if not some & set(without)), key=lambda v: (Guesser._worth(v[0], v[1]), v[0]), default=(0.0, 0.0, []))

    def _fewest(self, tries: Dict[FrozenSet[str], Tuple[float, float, List[Interval]]], kinds: List[str], out: float) -> List[str]:
        """The fewest kinds to stop sharing so it can't tell any more."""
        for size in range(1, len(kinds)):
            fits = [some for some in combinations(kinds, size) if self._state(self._best(tries, some)[0], out) == "no"]
            if fits:
                return list(min(fits, key=lambda some: self._best(tries, some)[0]))
        return kinds

    @staticmethod
    def _words(signs: List[Sign]) -> str:
        """"Things turned up, moved or went away 59 times, and someone was in view every time."""
        if signs[0].kind == "presence":
            return "You share when someone is seen."
        if signs[0].kind == "activities":
            return "Somebody has to be there to do it."
        out = []
        for away in (False, True):
            some = sorted((s for s in signs if s.away == away), key=lambda s: (s.did in ("left the room", "came in"), -s.n))
            for what in list(dict.fromkeys(s.what for s in some))[:2]:
                xs = [s for s in some if s.what == what][:3]
                n, m = sum(s.n for s in xs), sum(s.n - s.home if away else s.home for s in xs)
                did = [s.did for s in xs if s.did]
                did = [d.removeprefix("was ") if i and did[0].startswith("was ") else d for i, d in enumerate(did)]
                verbs = f"{', '.join(did[:-1])} or {did[-1]}" if len(did) > 1 else "".join(did)
                out.append(f"{f'{what} {verbs}'.strip()} {'twice' if n == 2 else f'{n} times'}, and {'nobody' if away else 'someone'} was in view {'every time' if m == n else f'{m} of those times'}.")
        return " ".join(out)


__all__ = ["Guesser", "Guess", "KIND_NAMES"]
