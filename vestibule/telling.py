"""Alerts in plain words: "if Biscuit hasn't eaten by 9 am", "when a package has been on the porch for an hour".

They come in a few shapes:
- it happens             "when the doorbell rings", "when someone is on the porch between 11 pm and 5 am"
- it hasn't, by a time   "if the dog hasn't eaten by 9 am on weekdays"
- it still is, at a time "if a package is still on the porch at 6 pm"
- it has gone on         "when the dog has been alone for 5 hours", "if nobody has been in the kitchen for 12 hours"
- it's unusual           "when something unusual happens" (unusual.py)

What an alert is about is read by the same strict reader as questions (asking.py): if a word isn't understood,
it says so, so an alert never quietly means something else. Before it's saved, `rehearse` tries it on the last
two weeks of this home, to show how often it would have gone off.
"""
from __future__ import annotations

import re
from bisect import bisect_left
from dataclasses import dataclass, field, replace
from datetime import datetime, time as dtime, timedelta, timezone, tzinfo
from itertools import accumulate
from typing import Any, Dict, Iterator, List, Optional, Tuple

from .answers import AWAY as OUT, BY_DAY, HOME_GAP, MOVED, Occasion, _merge, _of, _same_thing, _strip, duration, everyone_out, not_asleep, occasions
from .asking import FILLER, MENTIONS, PEOPLE, PETS, RELATIVES, Doing, Question, Unshared, read
from .boundaries import in_window
from .changes import Change, canon_name
from .memory import THINGS_KEPT, parse_iso
from .story import GAP, at_home, event_words, in_the, many, outdoors, people_seen, say
from .unusual import Unusual, unusual
from .when import _N, _T, DAYS, PARTS, WORDS, _guess, _hour, clock

REHEARSE_DAYS = 14
LATE = timedelta(minutes=60)           # an alert that couldn't go off on time (the app was off) still does within this
SOON = 30                              # "when nobody is home", without saying for how long: after half an hour
OFTEN = timedelta(minutes=5)           # the same thing again within this isn't told again
GRACE = timedelta(minutes=2)           # what happened just before the time may still be on its way into the record
MORNING = 5                            # "by 9 am" is since then: who went to bed at half past midnight isn't up yet
PARCHED = ("plant_needs_water", "plant_unwell")
WEEK = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
EATS = {"sleep": "sleeps", "rest": "lies down", "eat": "eats", "drink": "drinks", "play": "plays", "walk": "walks around", "wait": "waits"}
RINGS = {"doorbell": ("the doorbell rings", "the doorbell hasn’t rung"), "baby_crying": ("a baby cries", "no baby has cried"), "dog_bark": ("a dog barks", "no dog has barked"),
         "smoke_alarm": ("the smoke alarm goes off", "the smoke alarm hasn’t gone off"), "glass_breaking": ("glass breaks", "no glass has broken")}


_BE = {"clos": "closed", "shut": "closed", "lock": "locked", "unlock": "unlocked"}


class Unclear(ValueError):
    """The alert isn't understood. The message says what's missing, for whoever is typing it."""


@dataclass
class Tell:
    shape: str                         # happens | not_by | still_at | lasts | unusual
    about: str                         # as in asking.Question
    subject: str = ""
    doing: Optional[Doing] = None
    rooms: Optional[List[str]] = None
    gone: bool = False
    moved: bool = False                # a thing being moved, rather than turning up
    state: str = ""
    absent: bool = False               # lasts: it's *not* happening that has gone on
    pet: str = ""                      # "the dog is alone": nobody home, said about the dog
    back: bool = False                 # someone comes home: an arrival after everyone was out
    away: bool = False                 # only while nobody is home
    by: str = ""                       # not_by, still_at: "09:00"
    minutes: int = 0                   # lasts
    start: str = ""                    # only between these times of day
    end: str = ""
    days: List[int] = field(default_factory=list)         # 0 is Monday; empty: every day
    note: str = ""                     # something to know before saving it; not kept

    # -- kept with the alert

    def params(self) -> Dict[str, Any]:
        out = {k: v for k, v in self.__dict__.items() if v not in ("", None, False, 0, []) and k not in ("doing", "note")}
        return {**out, **({"doing": self.doing.__dict__} if self.doing else {})}

    @classmethod
    def load(cls, p: Dict[str, Any]) -> "Tell":
        known = {k: v for k, v in p.items() if k in cls.__dataclass_fields__ and k != "doing"}
        return cls(**known, doing=Doing(**p["doing"]) if p.get("doing") else None)

    @property
    def question(self) -> Question:
        return Question("", "", self.about, self.subject, self.doing, self.rooms, gone=self.gone, state=self.state)

    @property
    def nobody_home(self) -> bool:
        return self.shape == "lasts" and self.absent and self.about == "people" and self.rooms is None

    # -- in words

    def _who(self, names: Dict[str, str]) -> str:
        return ("a pet" if self.subject == "pet" else names.get(self.subject) or f"the {self.subject}") if self.about in ("pet", "pet_doing") else "someone"

    @property
    def _place(self) -> str:
        return " or ".join(in_the(r) for r in self.rooms or [])

    def _join(self, *bits: str) -> str:
        return " ".join(b for b in bits if b)

    def happens(self, names: Dict[str, str]) -> str:
        """"Biscuit eats", "a package turns up on the porch"."""
        who, a = self._who(names), "" if many(self.subject) else "an " if self.subject[:1] in "aeiou" else "a "
        if self.about == "people":
            return "someone comes home" if self.back else f"someone is {self._place or 'home'}"
        if self.about in ("activity", "pet_doing") and self.doing:
            what = EATS.get(self.doing.key) if self.about == "pet_doing" else None
            return self._join(who, what or f"is {say(self.doing.ing)}", self._place)
        if self.about == "pet":
            return f"{who} is {self._place or 'in view'}"
        if self.about == "thing":
            be = "are" if many(self.subject) else "is"
            return self._join(f"the {self.subject} {be} gone", f"from the {' or '.join(self.rooms or [])}" if self.rooms else "") if self.gone else \
                self._join(f"the {self.subject} {be} moved", self._place) if self.moved else self._join(f"{a}{self.subject} turn{'' if many(self.subject) else 's'} up", self._place)
        if self.about == "food":
            return self._join(f"there’s {self.subject or 'food'}", self._place)
        if self.about == "sound":
            return self._join(RINGS.get(self.subject, (say(self.subject),))[0], self._place)
        if self.about == "sensor":
            return f"the {self.subject.lower()} {({'open': 'opens', 'clos': 'closes', 'shut': 'closes', 'lock': 'locks', 'unlock': 'unlocks', 'on': 'goes on', 'off': 'goes off'}).get(self.state, 'changes')}"
        return f"the {self.subject.lower()} is watered" if self.state == "water" else f"{'the ' + self.subject.lower() if self.subject else 'a plant'} needs water or looks worse"

    def hasnt(self, names: Dict[str, str]) -> str:
        """"Biscuit hasn’t been seen eating", "nobody has been in the kitchen"."""
        who = self._who(names)
        if self.about == "people":
            return "nobody has come home" if self.back else f"nobody has been {self._place or 'in view'}"
        if self.about == "activity" and self.doing:
            return self._join("nobody has been", say(self.doing.ing), self._place)
        if self.about in ("pet", "pet_doing"):
            return self._join(f"{who} hasn’t been seen", say(self.doing.ing) if self.doing else "", self._place)
        if self.about == "thing":
            return f"the {self.subject} {'haven’t' if many(self.subject) else 'hasn’t'} gone" if self.gone else self._join(f"no {self.subject} {'have' if many(self.subject) else 'has'} turned up", self._place)
        if self.about == "food":
            return self._join(f"there has been no {self.subject or 'food'}", self._place)
        if self.about == "sound":
            return RINGS.get(self.subject, ("", "it hasn’t been heard"))[1]
        if self.about == "sensor":
            return f"the {self.subject.lower()} hasn’t {({'open': 'opened', 'clos': 'closed', 'shut': 'closed', 'lock': 'been locked', 'unlock': 'been unlocked', 'on': 'gone on', 'off': 'gone off'}).get(self.state, 'changed')}"
        return f"{'the ' + self.subject.lower() if self.subject else 'no plant'} has{'n’t' if self.subject else ''} been watered"

    def goes_on(self, names: Dict[str, str]) -> str:
        """"Biscuit has been alone", "the package has been on the porch"."""
        be = _BE.get(self.state, self.state)
        if self.absent and self.about == "thing":
            return f"the {self.subject} {'haven’t' if many(self.subject) else 'hasn’t'} been {self._place or 'in view'}"
        if self.absent and self.about == "sensor" and be:
            return f"the {self.subject.lower()} hasn’t been {be}"
        if self.absent:
            return f"{names.get(self.pet) or 'the ' + self.pet} has been alone" if self.pet else self.hasnt(names)
        who = self._who(names)
        if self.about == "people":
            return f"someone has been {self._place or 'in view'}"
        if self.about in ("activity", "pet", "pet_doing"):
            return self._join(f"{who} has been", say(self.doing.ing) if self.doing else "", self._place or ("" if self.doing else "in view"))
        if self.about == "sensor":
            return f"the {self.subject.lower()} has been {be}"
        return f"the {self.subject} {'have' if many(self.subject) else 'has'} been {self._place or 'in view'}"

    def stands(self, names: Dict[str, str]) -> str:
        """"The package is still on the porch", "the keys aren’t in the living room"."""
        are = many(self.subject)
        if self.absent and self.about == "sensor":
            return f"the {self.subject.lower()} isn’t {_BE.get(self.state, self.state)}"
        if self.absent:
            return f"the {self.subject} {'aren’t' if are else 'isn’t'} {self._place or 'in view'}"
        return self.goes_on(names).replace(" has been ", " is still ").replace(" have been ", " are still ")

    def words(self, names: Optional[Dict[str, str]] = None) -> str:
        """The alert, said back: "If Biscuit hasn’t been seen eating by 9 am, on weekdays"."""
        names = names or {}
        if self.shape == "unusual":
            out = f"When something is unusual{' about ' + self._who(names) if self.about == 'pet' else ''}"
        elif self.shape == "still_at":
            out = f"If {self.stands(names)} at {_clock(self.by)}"
        elif self.shape == "happens":
            out = f"When {self.happens(names)}"
        elif self.shape == "not_by":
            out = f"If {self.hasnt(names)} by {_clock(self.by)}"
        else:
            out = f"When {self.goes_on(names)} for {_long(self.minutes)}"
        if self.away:
            out += " while nobody is home"
        if self.start and self.end:
            a, b = _clock(self.start), _clock(self.end)
            out += f", between {a[:-3] if a[-3:] == b[-3:] and a[-3:] in (' am', ' pm') else a} and {b}"
        if self.days:
            out += ", " + ("on weekdays" if self.days == [0, 1, 2, 3, 4] else "at the weekend" if self.days == [5, 6] else "on " + _and([WEEK[d] + "s" for d in self.days]))
        return out

    def went_off(self, names: Optional[Dict[str, str]] = None) -> str:
        """What's told when a time or a length of time has passed: "Biscuit hasn’t been seen eating by 9 am"."""
        names = names or {}
        if self.shape == "lasts" and self.absent and self.pet:      # a camera sees that nobody is in view, not that nobody is there
            text = f"nobody has been in view for {_long(self.minutes)}, so {names.get(self.pet) or 'the ' + self.pet} may be alone"
        else:
            text = f"{self.hasnt(names)} by {_clock(self.by)}" if self.shape == "not_by" else \
                f"{self.stands(names)} at {_clock(self.by)}" if self.shape == "still_at" else f"{self.goes_on(names)} for {_long(self.minutes)}"
        return text[:1].upper() + text[1:]

    # -- on the record

    def fits(self, t: datetime, tz: tzinfo) -> bool:
        """Whether this is one of its days, and a time of day it's about."""
        return (not self.days or t.astimezone(tz).weekday() in self.days) and (not (self.start and self.end) or in_window(t, self.start, self.end, tz))

    def matches(self, c: Change) -> bool:
        """Whether one change is what "it happens" is about. Where and when are looked at separately."""
        k, q = c.kind, self
        if self.shape != "happens":
            return False
        if q.about == "people":
            return k == "arrived"
        if q.about == "activity" and q.doing:
            return k == "activity_started" and re.search(q.doing.seen, c.subject) is not None
        if q.about == "pet":
            return k == "pet_appeared" and q.subject in ("pet", c.subject)
        if q.about == "pet_doing" and q.doing:
            return k in ("pet_appeared", "pet_activity") and q.subject in ("pet", c.subject) and re.search(q.doing.seen, c.after or c.detail or "") is not None
        if q.about == "thing":
            return k == ("object_gone" if q.gone else "object_moved" if q.moved else "object_appeared") and _same_thing(c.subject, q.subject)
        if q.about == "food":
            return k == "food_appeared" and (not q.subject or _same_thing(c.subject, q.subject))
        if q.about == "sound":
            return k == "sound_detected" and c.subject == q.subject
        if q.about == "sensor":
            return k == "sensor_changed" and c.subject == q.subject and (not q.state or re.search(rf"\b{q.state}", f"{c.after} {c.detail}".lower()) is not None)
        if q.about == "plant":
            return k in (("plant_watered",) if q.state == "water" else PARCHED) and (not q.subject or c.subject == q.subject)
        return False


def _clock(hhmm: str) -> str:
    h, m = map(int, hhmm.split(":"))
    return clock(datetime(2000, 1, 1, h, m))


def _long(minutes: int) -> str:
    if minutes % 1440 == 0:
        return f"{minutes // 1440} day{'' if minutes == 1440 else 's'}"
    return "an hour" if minutes == 60 else "half an hour" if minutes == 30 else duration(minutes)


def _and(xs: List[str]) -> str:
    return xs[0] if len(xs) == 1 else f"{', '.join(xs[:-1])} and {xs[-1]}"


# ---------------------------------------------------------------------------- reading it

_LEAD = re.compile(r"^(?:please |hey |ok(?:ay)? )*(?:(?:can|could|would) you )?(?:(?:tell|let|alert|notify|warn|remind|ping|message|text) (?:me|us)(?: know)? ?)?(?:about it )?"
                   r"(?:(?:if|when|whenever|once|as soon as|every ?time|each time|in case|that) )?")
_NOT = r"\b(?:has|have|had|did|does|do|is|are|was|were)n't\b|\b(?:nobody|no ?one|not|never|no)\b"
_YES = {"nobody": "someone", "noone": "someone", "no one": "someone", "not": "", "never": "", "no": "a"}
# What a sentence can be about, of all that asking.py knows. "When the dog wakes up" is a fine question, but an
# alert would take it for "when the dog sleeps", so what's not listed here isn't accepted.
FINE = {"tell", "now", "where", "whether", "when", "away", "empty", "left_home", "came_home", "unusual"}
NEEDS_WATER = r"\b(?:needs?|wants?|could use) (?:some |more )?water(?:ing)?\b|\blooks? (?:worse|bad|unwell|sick|dry|limp)\b|\bis (?:dry|thirsty|dying|unwell)\b|\b(?:wilts?|droops?|is wilting|is drooping)\b"
SWITCHED = r"\b(?:is|are|was|were|been|turns?|turned|left|goes|go) (?:still )?(?:on|off)$|\b(?:opens?|opened|closes?|closed|unlocks?|unlocked|locks?|locked|running|done|finished|finishes|beeps?|ready)$|\b(?:is|are|been|left) (?:still )?open$"
_SAYS = r"(?:'s|'re|'m| is| are| am)? ?"
AWAY = rf"\b(?:while|when|and|with|if) (?:(?:nobody|no ?one){_SAYS}(?:at home|home|here|there|around|in)|(?:everyone|everybody|we|i|they){_SAYS}(?:all )?(?:out|away|gone|at work|not (?:at home|home|here|there|in))|the (?:house|home) is empty)\b|^(?:nobody|no ?one) is (?:at home|home) and\b"
AT_HOME = rf"\b(?:while|when|and|with|if) (?:someone|somebody|anyone|anybody|everyone|everybody|we|i|they){_SAYS}(?:all |both )?(?:at home|home|here|around|in)\b"
EVERYONE = r"^(?:everyone|everybody|all of us|both of us|we both|we all|we(?:'re| are) (?:all|both))\b.*\b(?:home|back|here|in)\b"
COMES = r"\b(?:come|comes|came|arrives?|arrived|delivered|(?:turn|show)(?:s|ed)? up|appears?|appeared|get|gets|got|here|there)\b"
HELP = "That isn’t clear yet. Say what it’s about (a pet, a thing, a room or a sound) and, if you like, when."


def _hhmm(h: float) -> str:
    h = h % 24
    return f"{int(h):02d}:{round((h % 1) * 60):02d}"


def _there(m: re.Match) -> str:
    return " ".join(x for x in (m.group(3), (m.group(1) or "is") + (" been" if m.group(1) else ""), (m.group(2) or "").strip()) if x)


def understand(text: str, view, now: datetime, tz: tzinfo, names: Optional[Dict[str, str]] = None) -> Tell:
    """What an alert means, or `Unclear` with what's missing."""
    q = re.sub(r"\s+", " ", re.sub(r"[?!,;]|\.(?!\d|m)", " ", re.sub(r"[\u2018\u2019]", "'", text.lower()))).strip()
    q = _LEAD.sub("", q).strip()
    # "There's a raccoon on the porch" says that a raccoon is on the porch.
    q = re.sub(r"^there(?:'s| is| are| (has|have) been) (still )?((?:no|any|some|an?|\w+one|\w+body)\b.*?)(?= (?:on|in|at|by|near|under|inside|outside|for|between|after|before|while|when)\b|$)", _there, q)
    if not q:
        raise Unclear(HELP)

    def take(pattern: str) -> Optional[re.Match]:
        nonlocal q
        m = re.search(pattern, q)
        if m:
            q = re.sub(r"\s+", " ", f"{q[:m.start()]} {q[m.end():]}").strip()
        return m

    away = take(AWAY) is not None
    if re.search(AT_HOME, q):
        raise Unclear("An alert can wait for nobody to be home, but not for somebody to be.")
    if re.search(EVERYONE, q):
        raise Unclear("The cameras don’t know who’s who, so an alert can’t tell when everyone is home. “When someone comes home” works.")

    # --- which days
    days: List[int] = []
    if take(r"\b(?:on )?(?:week ?days|work ?days|school ?days)\b"):
        days = [0, 1, 2, 3, 4]
    elif take(r"\b(?:on |at |in )?(?:the )?week ?ends?\b"):
        days = [5, 6]
    else:
        m = take(rf"\bon ((?:(?:{'|'.join(DAYS)})s?(?:,? and |,? or |, | )?)+)(?=$|\s)")
        if m:
            days = sorted({DAYS.index(d) for d in re.findall("|".join(DAYS), m.group(1))})
        take(r"\b(?:every|each|any) ?day\b|\bdaily\b")

    # --- how long, by when, between when
    minutes = 0
    m = take(rf"\b(?:for |in |after |during )?(?:the last |the past )?(?:more than |over |longer than |at least |about )?{_N}(?: full| whole)? (minute|min|hour|hr|day)s?(?: and (a half|{_N} minutes?))?(?: or (?:more|longer))?(?: later| straight| in a row)?\b")
    if m:
        n = float(WORDS.get(m.group(1), 0) or m.group(1))
        unit = {"m": 1, "h": 60, "d": 1440}[m.group(2)[0]]
        more = 0.5 * unit if m.group(3) == "a half" else float(WORDS.get(m.group(4) or "", 0) or m.group(4) or 0) if m.group(3) else 0
        minutes = round(n * unit + more)
        if not 1 <= minutes <= 14 * 1440:
            raise Unclear("The length of time has to be between a minute and two weeks.")
    not_ = re.search(_NOT, q) is not None
    by, start, end, point = "", "", "", ""
    m = take(rf"\b(?:only )?(?:between|from) {_T} (?:and|to|until|till|-) {_T}")
    if m:
        b, said_b = _hour(m.groups()[4:8])
        a, said_a = _hour(m.groups()[:4])
        if said_b and not said_a and b >= 12 and int(m.group(1) or 12) < 12 and a + 12 < b:
            a += 12                                        # "between 2 and 4 pm"
        start, end = _hhmm(a if said_a or said_b else _guess(a)), _hhmm(b if said_b or b > a else b + 12)
    elif not_ and (m := take(rf"\b(?:by|before|until|till|at) (?:about |around )?{_T}")):
        h, said = _hour(m.groups())
        by = _hhmm(h if said else _guess(h))
    elif m := take(rf"\b(before|after|by|at|around) (?:about |around )?{_T}"):
        h, said = _hour(m.groups()[1:])
        h = h if said else _guess(h)
        point = _hhmm(h) if m.group(1) == "at" else ""
        start, end = (_hhmm(h), "05:00" if h >= 17 else "23:59") if m.group(1) == "after" else ("00:00", _hhmm(h)) if m.group(1) in ("before", "by") else (_hhmm(h - 0.5), _hhmm(h + 0.5))
    elif take(r"\b(?:at |during the |in the )?(?:night|nighttime|night time)\b|\bovernight\b|\bafter dark\b"):
        start, end = "22:00", "06:00"
    elif take(r"\b(?:during|in) the day(?:time)?\b"):
        start, end = "08:00", "20:00"
    elif m := take(r"\b(?:in|during) the (morning|afternoon|evening)s?\b"):
        start, end = _hhmm(PARTS[m.group(1)][0]), _hhmm(min(PARTS[m.group(1)][1], 23.99))
    if by and minutes:
        raise Unclear("Say either by what time, or for how long. Not both in one alert.")

    # --- what it's about, as something that does happen
    still = re.search(r"\bstill\b", q) is not None
    if still and not by and (m := re.search(r"^(\d\d):(\d\d)$", start)) and minutes == 0:      # "still on the porch at 6 pm" was read as around 6
        mid = (int(m.group(1)) * 60 + int(m.group(2)) + (30 if end != "23:59" and start != "00:00" else 0)) % 1440
        by, start, end = f"{mid // 60:02d}:{mid % 60:02d}" if start != "00:00" else end, "", ""
    fact = re.sub(r"\b(has|have|had|did|does|do|is|are|was|were)n't\b", r"\1", q)
    fact = re.sub(r"\b(?:nobody|no ?one|not|never|no)\b", lambda w: _YES[re.sub(r"\s+", " ", w.group(0))], fact)
    fact = re.sub(r"\b(?:still|yet|anymore|any more|again|suddenly|ever)\b", " ", fact)
    fact = re.sub(r"\bback(?: home)?\b(?! (?:yard|garden|door))", "home", fact)
    dry = re.search(NEEDS_WATER, fact) is not None
    fact = re.sub(r"\s+", " ", re.sub(NEEDS_WATER, " ", fact) if dry else fact).strip()
    x, new = _about(fact, view, now, tz, names or {})
    home = x.about == "people" and x.rooms is None
    back = home and (x.ask == "came_home" or re.search(r"\b(?:come|comes|came|coming|get|gets|got|arrive|arrives|arrived|return|returns|is|are) (?:back|home|in)\b(?<!is home)(?<!are home)(?<!is in)(?<!are in)|\breturns?\b", fact) is not None)
    left = x.about == "people" and (x.ask == "left_home" or re.search(r"\b(?:leaves?|left|(?:goes|go|head|heads|gone|going) out)\b", fact) is not None)
    alone = x.about == "people" and re.search(r"\b(?:alone|by (?:him|her|it)self|on (?:his|her|its) own|empty|unattended|out|away|gone)\b", fact) is not None and not left
    t = Tell("happens", x.about, x.subject, x.doing, x.rooms, x.gone, x.about == "thing" and re.search(r"\bmov(?:e|es|ed|ing)\b", fact) is not None, x.state,
             away=away or x.ask == "away", back=back and not (minutes and (not_ or re.search(r"\bbeen (?:home|in)\b", fact))), by=by, minutes=minutes, start=start, end=end, days=days)
    if x.spot and t.about in ("thing", "food"):
        t.note = " ".join(filter(None, [t.note, f"Alerts go by the room, so “{x.spot}” is left out."]))
    if new:
        t.note = f"Your cameras haven’t noticed {'any' if many(t.subject) else 'an' if t.subject[:1] in 'aeiou' else 'a'} {t.subject} yet, so it depends on your model whether they would."
    if x.ask == "unusual":
        if by or minutes or start or not_ or t.about not in ("anything", "people", "pet"):
            raise Unclear("“Unusual” goes by what your home is normally like. It can’t be combined with a time or a room.")
        t.shape, t.about = "unusual", "pet" if t.about == "pet" else "anything"
        return t
    if t.about == "anything" or (dry and t.about != "plant") or (t.about == "plant" and not dry and not t.state):
        raise Unclear(HELP)
    if t.about in ("pet", "pet_doing", "activity", "mention") and re.search(r"\b(?:gone|goes|disappear\w*|leaves?|left|away|missing|lost)\b", fact):
        raise Unclear(f"A camera can’t tell leaving from being out of view. Try “if {t._who(names or {})} hasn’t been seen for 6 hours”.")
    if t.about == "mention":
        raise Unclear("An alert can go by a sound (“when a baby cries”) or by what someone does, but not by who it is.")
    if left and x.rooms:
        raise Unclear("An alert can’t go by someone leaving a room. Try “if nobody has been in the kitchen for an hour”.")
    if left or alone:
        t.about, t.pet, t.back, not_ = "people", x.pet, False, True
    if point and not (by or minutes or not_) and t.about in ("thing", "sensor") and re.search(r"\b(?:is|are)\b", fact) and not t.gone and not re.search(COMES, fact):
        by, start, end, still = point, "", "", True
        t.by, t.start, t.end = by, "", ""
    if by and still and t.about == "people" and t.rooms is None and not_:      # "still empty at 5 pm"
        t.shape, t.back, t.pet = "not_by", True, ""
    elif by and still:
        if not_ or t.about not in ("thing", "sensor"):
            raise Unclear("“Still” at a certain time works for a thing or a sensor. For example “if a package is still on the porch at 6 pm”.")
        t.shape = "still_at"
    elif by and (t.about == "thing" and not t.gone and not re.search(COMES, fact) or t.about == "sensor" and t.state in ("clos", "shut", "lock", "off")):
        t.shape, t.absent = "still_at", True
    elif by:
        t.shape, t.back = "not_by", home and re.search(r"\b(?:home|back)\b", fact) is not None      # "if nobody is home by 4 pm"
    elif minutes or (not_ and t.about == "people"):
        t.shape, t.absent, t.minutes = "lasts", not_, minutes or SOON
        if not t.absent and t.about in ("sound", "food", "plant", "mention"):
            raise Unclear("That happens in a moment, so it can’t go on for a while.")
        if t.absent and t.gone:
            t.absent, t.gone = False, False                # "hasn't been picked up for 2 hours": it's still there
    elif not_:
        raise Unclear("By when? For example “by 9 am”, or “for 12 hours”.")
    if t.shape == "not_by" and t.gone:                     # "hasn't been picked up by 6 pm": it's still there then
        t.shape, t.gone = "still_at", False
    if (t.away or t.moved or (t.back and t.shape != "not_by")) and t.shape != "happens":
        raise Unclear("That only goes with something that happens, like a sound or someone coming home.")
    quiet = t.shape == "not_by" or t.absent
    who = x.note and f"{x.note} {'If someone else is there, it stays quiet.' if quiet and t.rooms else 'If someone else is home, it stays quiet.' if quiet else 'It goes off for anyone.'}"
    t.note = " ".join(filter(None, [who, t.note, _goes_by(t, view)]))
    return t


def _goes_by(t: Tell, view) -> str:
    """How it's decided that nobody is home, or that someone comes home, for whoever is about to rely on it."""
    if not (t.away or t.back or t.nobody_home):
        return ""
    rooms = [c.room.lower() for c in view.cameras()]
    door = " or ".join(sorted({in_the(r) for r in rooms if outdoors(r)})) if any(not outdoors(r) for r in rooms) else ""
    how = "“Nobody home” means nobody in view for 45 minutes, or for 5 daytime hours after a night." if t.away else \
        "“Coming home” means someone in view after 45 minutes without anyone, or after 5 daytime hours when there was a night in between." if t.back and t.shape == "happens" else \
        "This goes by whether anyone is in view."
    if t.nobody_home and t.minutes < 16 * 60:          # longer than that has a day in it anyway
        how += " After a night it waits for 5 daytime hours, because people sleep where no camera looks."
    return how + (f" A few minutes {door} don’t count as being home: that could be a delivery." if door else "")


_SOMEONE = "|".join([*PETS.values(), *MENTIONS.values(), PEOPLE, RELATIVES])


def _about(fact: str, view, now: datetime, tz: tzinfo, names: Dict[str, str]) -> Tuple[Question, bool]:
    missed: List[str] = []
    try:
        x = read(fact, view, now, tz, names, missed=missed)
        if x is not None and x.when is None and not x.hours and (x.about in ("sensor", "sound", "activity") or not re.search(SWITCHED, fact)):
            if x.ask not in FINE:
                raise Unclear("An alert can go by something beginning, not happening or going on for too long, but not by it ending." if x.ask == "ended" else "That sounds like a question. You can ask it on Home.")
            return x, False
        # A thing no camera here has ever named can still turn up one day: read the rest as if it were a package.
        m = re.match(r"^(?:an?|the|my|our|some|any) ([a-z][a-z -]{1,30}?)(?= (?:is|are|was|were|has|have|appears?|shows? up|turns? up|comes?|arrives?|moves?|gets?|disappears?)\b)", fact)
        if x is None and m and not re.search(SWITCHED, fact) and not any(w in FILLER or re.fullmatch(_SOMEONE, w) for w in m.group(1).split()):
            y = read(fact.replace(m.group(1), "package", 1), view, now, tz, names)
            if y is not None and y.about == "thing" and y.when is None and y.ask in FINE:
                y.subject = canon_name(m.group(1)) or m.group(1)
                return y, True
    except Unshared as u:
        if not re.search(SWITCHED, fact):
            raise Unclear(f"No camera covers the {u.room}.") from None
    if re.search(SWITCHED, fact):
        raise Unclear("A camera can’t tell whether something is on, open or finished. If Home Assistant can, connect it, and an alert can go by that.")
    if any(re.search(rf"\b(?:{p})\b", fact) for p in MENTIONS.values()):
        raise Unclear("An alert can go by a sound (“when a baby cries”) or by what someone does, but not by who it is.")
    if missed:
        raise Unclear(f"Vestibule doesn’t know {_and([f'“{w}”' for w in missed[:3]])}. An alert can be about people, a pet, a thing, a room, a sound or a plant.")
    raise Unclear(HELP)


_WANTS = re.compile(r"^(?:please |hey |ok(?:ay)? )*(?:(?:can|could|would|will) you )?(?:please )?(tell|let|alert|notify|warn|remind|ping|message|text) (?:me|us)(?: know)?(?: (when|whenever|once|as soon as|every ?time|each time|next time|in case|if)\b| about it)")
_PAST = re.compile(r"\b(?:did|was|were|had|ate|came|went|left|got|slept|arrived|rang|barked|last|first|usually|normally|yesterday|today|tonight|this (?:morning|afternoon|evening|week|month))\b")


def plainly(text: str) -> str:
    """"Let me know when the doorbell rings", as it's kept: "when the doorbell rings"."""
    return re.sub(r"^(?:(?:please|hey|ok|okay),? )*(?:(?:can|could|would|will) you )?(?:please )?(?:tell|let|alert|notify|warn|remind|ping|message|text) (?:me|us)(?: know)? (?=when|if|whenever|once|as soon as|every|each|in case|about)", "", text.strip(), flags=re.I)


def wanted(text: str, view, now: datetime, tz: tzinfo, names: Optional[Dict[str, str]] = None) -> Optional[Tell]:
    """An alert, if that's what this asks for: "let me know when the doorbell rings". "Tell me when the dog
    last ate" and "tell me if anyone is home" are questions. Raises `Unclear` for an alert that isn't."""
    q = re.sub(r"[\u2018\u2019]", "'", text.lower()).strip()
    m = _WANTS.match(q)
    if not m or _PAST.search(q):
        return None
    try:
        t = understand(text, view, now, tz, names)
    except Unclear:
        if m.group(1) == "tell" or (m.group(2) == "if" and m.group(1) == "let"):       # "tell me when the dog wakes up"
            try:
                if m.group(2) == "if" or read(text, view, now, tz, names) is not None:
                    return None
            except Unshared:
                pass
        raise
    return None if m.group(2) == "if" and m.group(1) in ("tell", "let") and t.shape == "happens" else t


def idea(x: Question, mem, now: datetime, tz: tzinfo, names: Dict[str, str]) -> str:
    """An alert that goes with a question. Who asks when the dog last ate may want to hear it if it hasn't."""
    if x.about == "pet_doing" and x.doing and x.doing.key == "eat" and x.subject != "pet":
        by = _an_hour_later(x, mem, now, tz)
        return f"if {names.get(x.subject) or 'the ' + x.subject} hasn’t eaten by {by}" if by else ""
    if x.about == "thing" and re.search(r"\b(?:package|parcel|letter|mail|delivery|envelope)s?\b", x.subject):
        return f"if a {x.subject} has been {in_the(x.rooms[0]) if x.rooms else 'in view'} for 2 hours" if x.rooms else f"when a {x.subject} turns up"
    if x.about == "sound" and x.subject in RINGS:
        return f"when {RINGS[x.subject][0]}"
    if x.ask == "unusual":
        return "when something unusual happens"
    if x.about == "plant" and x.subject:
        return f"when the {x.subject.lower()} needs water"
    if x.pet and x.about == "people":
        return f"when {names.get(x.pet) or 'the ' + x.pet} has been alone for 5 hours"
    return ""


def _an_hour_later(x: Question, mem, now: datetime, tz: tzinfo) -> str:
    """An hour after the first time of day it happens on most days, on the half hour: "9 am"."""
    from .answers import _Env
    midnight = datetime.combine(now.astimezone(tz).date(), dtime(0), tz)
    env = _Env(x, mem, mem, midnight, now, "today", now, tz, {}, False, midnight)
    days = env._past_days()
    at = env.usual_times(Question("", "when", x.about, x.subject, x.doing, x.rooms), days)[0] if len(days) >= 3 else []
    if not at or at[0] > 20 * 60:
        return ""
    m = -(-(at[0] + 60) // 30) * 30
    return _clock(f"{m // 60:02d}:{m % 60:02d}")


# ---------------------------------------------------------------------------- on the record

class _Company:
    """When someone was home, and so since when nobody had been. An alert can't look ahead, so everything goes by
    what was known at that moment."""

    def __init__(self, mem, start: datetime, end: datetime, now: datetime):
        never = datetime.max.replace(tzinfo=timezone.utc)
        seen, self.begin = people_seen(mem, start, end, now)
        self.visits, self.door = at_home(mem, seen, end, right_then=True)
        self._no_indoors = all(outdoors(c.room) for c in mem.cameras())
        self._starts = [v.start for v in self.visits]
        self._until = list(accumulate((v.end or never for v in self.visits), max))
        ends = [self.begin, *self._until]
        self.gaps = [Occasion(a, b) for a, b in zip(ends, [*self._starts, None]) if a != never and (b is None or b > a)]

    def inside(self, v) -> bool:
        return self._no_indoors or not outdoors(v.room)

    def last(self, at: datetime) -> datetime:
        """When someone was last home before a moment. Later than that moment: they still were."""
        i = bisect_left(self._starts, at)
        return self._until[i - 1] if i else self.begin

    def nobody(self, at: datetime, tz: tzinfo, least: timedelta = OUT, **how: Any) -> bool:
        """Whether nobody was home, going by what was known then."""
        gone = self.last(at)
        return gone < at and everyone_out(gone, at, tz, least, **how) and (gone > self.begin or at >= not_asleep(gone, tz))

    def at_the_door(self, a: datetime, b: datetime, tz: tzinfo) -> str:
        """"Someone was on the porch at 11:02 am.", to add to "nobody has been in view"."""
        xs = [v for v in self.door if a < v.start < b][-3:]
        return f". Someone was {_and([f'{in_the(v.room)} at {clock(v.start.astimezone(tz))}' for v in xs])}" if xs else ""


def _standing(t: Tell, mem, start: datetime, end: datetime) -> List[Occasion]:
    """From when to when a thing was somewhere, or a sensor said the same: from the change that says so until the
    one that says otherwise."""
    ids = None if t.rooms is None else [c.id for c in mem.cameras() if c.room.lower() in t.rooms]
    kinds = ["sensor_changed"] if t.about == "sensor" else ["object_appeared", "object_moved", "object_gone"]
    here: Dict[Tuple[str, str], Occasion] = {}
    out: List[Occasion] = []
    for e in mem.events(start - timedelta(days=14), end, camera_ids=ids, kinds=kinds, limit=50_000):
        if t.about == "sensor" and e["subject"] != t.subject or t.about != "sensor" and not _same_thing(e["subject"], t.subject):
            continue
        key, ts = (e["camera_id"], e["subject"]), parse_iso(e["ts"])
        on = e["kind"] != "object_gone" and (t.about != "sensor" or not t.state or re.search(rf"\b{t.state}", (e["after"] or e["text"]).lower()) is not None)
        if on and key not in here:
            here[key] = Occasion(ts, None, e["room"], [e["id"]])
        elif on:
            here[key].events.append(e["id"])
        elif key in here:
            o = here.pop(key)
            o.end = ts
            out.append(o)
    # Out of view for a moment is still there. Its being gone can't wait to see whether that was only a moment.
    out = _merge([*out, *here.values()], timedelta() if t.absent else 2 * MOVED, per_room=not t.absent)
    return [o for o in out if (o.end or end) > start]


def _going_on(t: Tell, mem, start: datetime, end: datetime, now: datetime, tz: tzinfo) -> List[Occasion]:
    """The stretches a "for so long" alert is about, however short, that could reach that between two moments."""
    first = mem.events(None, now, limit=1)
    begin, back = parse_iso(first[0]["ts"]) if first else now, timedelta(minutes=t.minutes)
    stands = t.about == "thing" or (t.about == "sensor" and (t.state != "" or not t.absent))
    while True:                        # what counts only between times of day may have begun long before
        since = start - back - timedelta(minutes=1)
        if stands:
            xs = _standing(t, mem, since, end)
        else:
            xs = occasions(t.question, mem, since, end, now, tz)
            xs = xs if t.absent else _merge(xs, GAP if t.about != "people" or t.rooms else HOME_GAP)
        if not (t.start and t.end) or since <= begin or any(o.start < start - timedelta(minutes=t.minutes) for o in xs):
            break
        back = max(back * 4, timedelta(days=1))
    if not t.absent:
        return xs
    return [Occasion(a.end, b.start if b else None, a.room, a.events) for a, b in zip(xs, xs[1:] + [None]) if a.end is not None]


def _counted(t: Tell, since: datetime, end: datetime, tz: tzinfo) -> Iterator[Tuple[datetime, datetime]]:
    """The time that counts, from a moment on: all of it, or on each day what's between its times of day. "Nobody
    has been in the kitchen for 3 hours, between 8 am and 8 pm" is at 11 when nobody came down for breakfast."""
    if not (t.start and t.end):
        yield since, end
        return
    at = lambda d, hhmm: datetime.combine(d, dtime(*map(int, hhmm.split(":"))), tz).astimezone(timezone.utc)  # noqa: E731
    d = since.astimezone(tz).date() - timedelta(days=1)                # they can run past midnight
    while at(d, t.start) < end:
        until = at(d + timedelta(days=int(t.end <= t.start)), t.end)
        if until > since:
            yield max(at(d, t.start), since), min(until, end)
        d += timedelta(days=1)


def _so_far(t: Tell, since: datetime, at: datetime) -> str:
    """What's told, when it has really been longer than was asked: "Nobody has been in the kitchen for 13 hours"."""
    m = round((at - since).total_seconds() / 60)
    return "" if m < t.minutes + 5 else replace(t, minutes=m // 5 * 5 if m < 180 else m // 60 * 60).went_off()


def goes_off(t: Tell, mem, start: datetime, end: datetime, now: datetime, tz: tzinfo) -> List[Occasion]:
    """Every moment it goes off (or would have) between two moments, with what it's about. `words`: what's told, when
    that's more than usual."""
    if t.shape == "unusual":
        return []                      # goes by whole days: see `strange`
    found = _happened if t.shape == "happens" else _at_a_time if t.shape in ("not_by", "still_at") else _for_so_long
    return sorted(found(t, mem, start, end, now, tz), key=lambda o: o.start)


def _happened(t: Tell, mem, start: datetime, end: datetime, now: datetime, tz: tzinfo) -> List[Occasion]:
    since = start - timedelta(days=1) if t.away else start         # it may have begun before nobody was home
    if t.moved or (t.about == "plant" and t.state != "water"):
        fits = lambda e: (not t.subject or (_same_thing(e["subject"], t.subject) if t.moved else e["subject"] == t.subject)) and (t.rooms is None or e["room"].lower() in t.rooms)  # noqa: E731
        xs = [Occasion(parse_iso(e["ts"]), parse_iso(e["ts"]), e["room"], [e["id"]])
              for e in mem.events(since, end, kinds=["object_moved"] if t.moved else list(PARCHED), limit=50_000) if fits(e)]
    else:
        xs = [] if t.back else occasions(t.question, mem, since, end, now, tz)
    if t.back or t.away:
        seen = _Company(mem, start, end, now)
        xs = [Occasion(v.start, v.start, v.room) for v in seen.visits if seen.inside(v) and seen.nobody(v.start, tz, back=True)] if t.back else _while_out(t, mem, xs, seen, tz)
    out: List[Occasion] = []
    last: Dict[str, datetime] = {}
    for o in sorted(xs, key=lambda o: o.start):
        if start <= o.start <= end and t.fits(o.start, tz) and o.start - last.get(o.room, start - timedelta(days=9)) >= OFTEN:
            last[o.room] = o.start
            out.append(Occasion(o.start, o.start, o.room, o.events, words=o.words if t.away else ""))
    return out


def _while_out(t: Tell, mem, xs: List[Occasion], seen: _Company, tz: tzinfo) -> List[Occasion]:
    """What happened while nobody was home. It takes 45 minutes to know that they're out. The doorbell five minutes
    after they left is told then, and so is the dog that was on the sofa all along."""
    out = []
    for g in seen.gaps:
        clear = g.start + OUT
        if g.end is not None and g.end < clear:
            continue
        for o in xs:
            at = max(o.start, clear)
            during = o.start >= g.start or (t.about in ("pet", "pet_doing", "activity") and (o.end is None or o.end > clear))
            if during and (g.end is None or at <= g.end) and seen.nobody(at, tz):
                out.append(Occasion(at, at, o.room, o.events[:1], words="" if at == o.start else _late(mem, o, g.start, tz)))
    return out


def _late(mem, o: Occasion, gone: datetime, tz: tzinfo) -> str:
    e = mem.db.execute("SELECT * FROM events WHERE id=?", (o.events[0],)).fetchone() if o.events else None
    if e is None:
        return ""
    text = told(Change(e["kind"], e["subject"], e["detail"] or "", before=e["before"] or "", after=e["after"] or ""), o.room, {})
    return f"{text} at {clock(o.start.astimezone(tz))}, while nobody was home" if o.start >= gone else f"{text}, and nobody is home"


def _at_a_time(t: Tell, mem, start: datetime, end: datetime, now: datetime, tz: tzinfo) -> List[Occasion]:
    out: List[Occasion] = []
    h, m = map(int, t.by.split(":"))
    there = _standing(t, mem, start, end) if t.shape == "still_at" else []
    seen = _Company(mem, start, end, now) if t.shape == "not_by" and t.about == "people" and t.rooms is None else None
    first = mem.events(None, now, limit=1)
    d, last_day = start.astimezone(tz).date(), end.astimezone(tz).date()
    while first and d <= last_day:
        at, dawn = (datetime.combine(d, x, tz).astimezone(timezone.utc) for x in (dtime(h, m), dtime(MORNING if h > MORNING else 0)))
        d += timedelta(days=1)
        if not start < at <= end or not t.fits(at, tz):
            continue
        if t.shape == "still_at":
            # A thing nobody has said anything about for days may have gone unnoticed: that isn't "still there".
            o = next((o for o in there if o.start < at and (o.end is None or o.end > at) and (t.about != "thing" or t.absent or at - o.start < THINGS_KEPT)), None)
            if t.absent != (o is not None):
                out.append(Occasion(at, at, o.room, o.events[-1:]) if o else Occasion(at, at))
        elif parse_iso(first[0]["ts"]) > dawn:
            continue                   # there's no telling what came before
        elif seen is None:
            if not occasions(t.question, mem, dawn, at, now, tz):
                out.append(Occasion(at, at))
        else:                          # late in the evening, who was last seen before 8 pm hasn't come home yet, and who was seen after has gone to bed
            last = seen.last(at)
            if seen.nobody(at, tz, by_day=timedelta(hours=2) if h >= 22 or h < MORNING else BY_DAY) if t.back else last < dawn:
                door = seen.at_the_door(max(last, dawn), at, tz)
                out.append(Occasion(at, at, words=t.went_off() + door if door else ""))
    return out


def _for_so_long(t: Tell, mem, start: datetime, end: datetime, now: datetime, tz: tzinfo) -> List[Occasion]:
    out: List[Occasion] = []
    long = timedelta(minutes=t.minutes)
    seen = _Company(mem, start, end, now) if t.nobody_home else None
    for o in [g for g in seen.gaps if g.end is None or g.end - g.start > long] if seen else _going_on(t, mem, start, end, now, tz):
        for a, b in _counted(t, o.start, end, tz):
            if o.end is not None and a >= o.end:
                break
            tries = [a + long, max(a + long, not_asleep(o.start, tz))] if seen else [a + long]
            at = next((x for x in tries if x <= b and (o.end is None or x < o.end) and (seen is None or seen.nobody(x, tz, long))), None)
            if at is not None and at > start and t.fits(at, tz):
                longer, door = _so_far(t, o.start, at), seen.at_the_door(o.start, at, tz) if seen else ""
                out.append(Occasion(at, at, o.room, o.events[-1:], words=(longer or t.went_off()) + door if longer or door else ""))
    return out


def strange(t: Tell, mem, upto: datetime, tz: tzinfo, over: bool = False, tried: Optional[Dict] = None) -> List[Tuple[Unusual, Occasion]]:
    """What's unusual on one day, up to a moment in it, with when each is told. `over`: that day has passed. `tried`:
    everything that would have been told by then, also what has turned out fine since. It's a dict for what several
    days in a row have in common."""
    from .answers import _Env
    midnight = datetime.combine(upto.astimezone(tz).date(), dtime(0), tz)
    env = _Env(Question("", "unusual", t.about, t.subject), mem, mem, midnight, upto, "today", upto, tz, {}, False, midnight, over=tried)
    days = env._past_days()
    return [(u, u.occasion or Occasion(u.at, u.at)) for u in (unusual(env, days, over, "now" if tried is None else "tried") if len(days) >= 3 else []) if t.about != "pet" or u.pet == t.subject]


def rehearse(t: Tell, mem, now: datetime, tz: tzinfo, names: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """How often it would have gone off in the last two weeks, in words and as days to draw."""
    first = mem.events(None, now, limit=1)
    midnight = datetime.combine(now.astimezone(tz).date(), dtime(0), tz)
    start = max(midnight - timedelta(days=REHEARSE_DAYS - 1), parse_iso(first[0]["ts"]) if first else now)
    days = (now.astimezone(tz).date() - start.astimezone(tz).date()).days + 1
    if not first or days < 2:
        return {"times": 0, "days": days, "text": "There’s no history yet to try it on.", "strip": [], "often": False}
    xs = goes_off(t, mem, start, now, now, tz)
    if t.shape == "unusual":           # judged at the end of each day that has enough days before it
        ends = [min(now, datetime.combine(midnight.date() - timedelta(days=k - 1), dtime(0), tz) - timedelta(seconds=1)) for k in range(days - 1, -1, -1)]
        tried: Dict = {}
        xs = sorted((o for e in ends for _, o in strange(t, mem, e, tz, e < now, tried)), key=lambda o: o.start)
    n, span = len(xs), f"the last {days} days"
    if not n:
        text = f"In {span} it wouldn’t have gone off."
    else:
        last = xs[-1].start.astimezone(tz)
        back = (now.astimezone(tz).date() - last.date()).days
        day = "today" if back == 0 else "yesterday" if back == 1 else last.strftime("on %A") if back < 7 else last.strftime("on %B %-d")
        times = "once" if n == 1 else "twice" if n == 2 else f"{n} times"
        text = f"In {span} it would have gone off {times}, {'' if n == 1 else 'last '}{day} at {clock(last)}."
        if n > 3 * days:
            text += " That’s a lot. A time of day or a room would make it quieter."
    return {"times": n, "days": days, "text": text, "strip": _strip(xs, start, now, now, tz) if n else [], "often": n > 3 * days}


# ---------------------------------------------------------------------------- going off

def right_then(t: Tell, mem, ts: datetime, tz: tzinfo) -> bool:
    """Whether a change that was just recorded sets it off. This asks the same rules as the rehearsal, so an
    alert goes off when it said it would: someone who was out of view for a minute hasn't "come home"."""
    upto = ts + timedelta(seconds=1)
    return any(abs((o.start - ts).total_seconds()) < 1 and not o.words for o in goes_off(t, mem, ts - timedelta(days=1), upto, upto, tz))


def due(t: Tell, mem, now: datetime, tz: tzinfo, since: Optional[datetime] = None) -> List[Occasion]:
    """For the alerts that go by the clock: what has come due in the last while and hasn't been told yet is
    the caller's to check. `since` is when it was made or last changed: it isn't about before that."""
    if t.shape == "happens" and not t.away:
        return []
    xs = goes_off(t, mem, max(now - LATE, since or now - LATE), now - GRACE, now, tz)
    return [o for o in xs if o.words] if t.shape == "happens" else xs         # what's told right away isn't told again


def usual_rooms(t: Tell, mem, now: datetime, tz: tzinfo) -> List[str]:
    """The rooms whose cameras would see it: the ones that were named, or else where it happens."""
    seen = {r for x in occasions(t.question, mem, now - timedelta(days=REHEARSE_DAYS), now, now, tz) for r in x.room.lower().split(", ")} if t.rooms is None and t.about != "people" else set()
    return t.rooms or sorted(seen) or [c.room.lower() for c in mem.cameras()]


def places(t: Tell, mem, o: Occasion) -> Tuple[str, str]:
    """(camera, room) of an alert that goes by the clock, for the house rules and for what agents may hear. "*" is
    the whole home: saying that something was *not* seen says something about every room it could have been in."""
    nothing = t.absent or t.shape == "not_by"
    rooms = (t.rooms or []) if nothing else [] if t.about == "people" and t.rooms is None else [o.room.lower().split(", ")[0]]
    cams = [c for c in mem.cameras() if c.room.lower() in rooms]
    return (cams[0].id, cams[0].room) if cams and (len(cams) == 1 or not nothing) else ("*", "")


KIND_OF = {"people": "left", "activity": "activity_started", "pet": "pet_left", "pet_doing": "pet_activity", "thing": "object_appeared", "food": "food_appeared", "sound": "sound_detected",
           "sensor": "sensor_changed", "plant": "plant_needs_water"}


def told(c: Change, room: str, names: Dict[str, str]) -> str:
    """One change, as an alert says it: "The package turned up on the doorstep, on the porch"."""
    where = f", {in_the(room)}" if room else ""
    if c.kind == "arrived":
        return f"{'1 person' if c.after == '1' else f'{c.after} people'} {in_the(room) or 'in view'}"
    if c.kind.startswith("pet_"):
        who = names.get(c.subject) or f"The {c.subject}"
        doing = say((c.after or c.detail or "").split(",")[0].strip())
        return f"{who} was {doing}{where}" if doing else f"{who} was {in_the(room) or 'in view'}"
    text = event_words({"kind": c.kind, "subject": c.subject, "detail": c.detail, "before": c.before, "after": c.after, "text": c.text()})
    return text + ("" if c.kind.startswith(("sensor", "plant")) else where)


__all__ = ["Tell", "Unclear", "understand", "wanted", "plainly", "idea", "usual_rooms", "rehearse", "goes_off", "right_then", "strange", "due", "places", "told", "KIND_OF"]
