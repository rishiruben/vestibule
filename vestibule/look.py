"""A look, right now: what the record can't answer, but a camera can.

"Is the stove on?" isn't in the record. A camera writes down what changed, and nobody can say in advance what
you'll wonder about on the way to the airport. So you get to see for yourself: the picture at once, and below it
what your model makes of it. The picture is the answer. The reading is help, and says so when it can't tell.

- For the resident only. An agent that asks the same hears that there's nothing about that.
- Nothing is kept: the picture stays in memory for ten minutes, and doesn't go into the history.
- Where a house rule says that nothing is recorded, or with the cameras switched off, there's no looking either.
"""
from __future__ import annotations

import asyncio
import math
import re
import secrets
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .asking import NOT_ABOUT_THE_RECORD, OTHER_ROOM, ROOMS, SAME_ROOM, _room
from .memory import utc_iso
from .privacy import Provenance
from .story import in_the, outdoors
from .vlm import TURNS, VLMConfig, prepare_image, say_images, yes_prob

KEEP, MOST = timedelta(minutes=10), 8
FRESH = timedelta(minutes=10)            # a phone's last picture, for as long as this
SURE, THERE = 0.6, 0.3                  # how sure the model has to be of an answer, and that the thing is there at all
CLEAR = 0.8                              # how far a question and its opposite have to be apart, in log-odds

# Where things usually are, for a home that hasn't said what its cameras see. "out": any camera outdoors.
USUAL: Sequence[Tuple[str, Sequence[str]]] = (
    (r"stoves?|ovens?|cookers?|hob|stove ?top|burners?|fridge|refrigerator|freezer|sink|tap|faucet|dish ?washer|microwave|kettle|toaster|counter(?: ?top)?|coffee (?:machine|maker)|pans?|pots?|dishes", ("kitchen",)),
    (r"couch|sofa|settee|tv|television|telly|fire ?place|(?:christmas )?tree|armchair|coffee table", ("living room",)),
    (r"crib|cot|bassinet|bab(?:y|ies)|toddler", ("nursery", "bedroom")),
    (r"bed|pillows?|night ?stand|alarm clock", ("bedroom", "nursery")),
    (r"desk|computer|monitor|printer|laptop", ("office", "living room")),
    (r"washer|washing machine|dryer|tumble dryer|iron(?:ing board)?|laundry", ("laundry room", "basement", "bathroom")),
    (r"bath(?: ?tub)?|shower|toilet", ("bathroom",)),
    (r"garage|cars?", ("garage", "driveway")),
    (r"front door|door ?step|door ?mat|mail ?box|packages?|parcels?|gate|lawn|grass|sprinklers?|hose|grill|barbecue|bbq|pool|trash|garbage|bins?|fence", ("porch", "driveway", "garden", "out")),
)
WEATHER = r"rain(?:ing|y)?|snow(?:ing|y)?|sunny|foggy|icy|wet outside|dark outside|light outside|weather"
SAME_THING = (("sofa", "couch", "settee"), ("tv", "television", "telly"), ("stove", "oven", "cooker", "hob", "stovetop", "burner"), ("fridge", "refrigerator"),
              ("crib", "cot"), ("sink", "tap", "faucet"), ("lamp", "light", "lights"), ("window", "windows"), ("counter", "countertop", "worktop"))
OPPOSITE = {"on": "off", "off": "on", "open": "closed", "closed": "open", "shut": "open", "full": "empty", "empty": "full", "clean": "dirty", "dirty": "clean", "wet": "dry", "dry": "wet",
            "asleep": "awake", "sleeping": "awake", "awake": "asleep", "up": "down", "down": "up", "messy": "tidy", "tidy": "messy", "dark": "bright", "bright": "dark", "running": "off", "lit": "out", "burning": "out"}
_STATES = "|".join(sorted({*OPPOSITE, "locked", "unlocked", "broken", "plugged in", "unplugged", "there", "left open", "ajar", "made"}, key=len, reverse=True))
_ASKING = r"^(?:please )?(?:(?:can i )?(?:check|see|look|tell me|find out|show me|do you see) (?:and see )?(?:if|whether) )?"
_WHO = r"(?:i|we|he|she|they|anyone|anybody|someone|somebody|my (?:wife|husband|partner|son|daughter|kids?))"
_NOT_NOW = (r"\b(?:yesterday|today|tonight|last|ago|earlier|ever|usual(?:ly)?|often|always|never|when|how long|how often|times|week(?:end)?s?|months?|days?|mon|tues|wednes|thurs|fri|satur|sun(?=day))(?:day)?\b"
            r"|\bthis (?:morning|afternoon|evening|week|month|year)\b|\b(?:at|since|until|before|after) (?:\d|noon|midnight)|\bwas\b|\bwere\b")


@dataclass
class Wanted:
    """What to look for, and where."""
    asked: str                                       # as it was said
    question: str = ""                               # as the model gets it; "" for only a picture
    yes: bool = False                                # it can be answered with yes or no
    thing: str = ""                                  # "stove"
    state: str = ""                                  # "on"
    cameras: List[str] = field(default_factory=list)  # the likely ones, the best first
    nowhere: str = ""                                # why there's nothing to look at
    first: bool = False                              # it asks for a picture, so the record's answer isn't wanted
    note: str = ""                                   # what no picture can show


def _tidy(q: str) -> str:
    q = re.sub(r"\s+", " ", re.sub(r"[‘’]", "'", q.lower())).strip(" ?!.")
    q = re.sub(r"\b(?:right now|at the moment|currently|just now|still|now)\b", " ", q)
    return re.sub(r"\s+", " ", q).strip()


def understand(question: str) -> Optional[Wanted]:
    """What a question asks to see, or None when it isn't about how something looks at this moment."""
    q = re.sub(r"^(?:(?:please|hey|ok|okay|so|and|(?:can|could|would|will) you|let me|i want to|i'd like to) )+", "", _tidy(question))
    if not q or re.search(_NOT_NOW, q) or re.search(NOT_ABOUT_THE_RECORD, q):
        return None
    m = re.match(r"^(?:(?:can|could|may) i )?(?:show(?: me)?|see|look (?:at|in|into|inside|on)|view|peek (?:at|in|into))(?: what's going on (?:in|on|at)| inside| in| on| at)? (?!if|whether|what|how|who)(?:the |my |our )?(.+)$", q)
    if m:
        return Wanted(question, thing=m.group(1), first=True)
    q = re.sub(_ASKING, "", q)
    m = re.match(r"^(?:what|how) (?:does|do) (?:the |my |our )?(.+?) look(?: like)?$", q)
    if m:
        return Wanted(question, _asked(q), False, m.group(1), first=True)
    verb = r"(?:close|closed|shut|lock|locked|turn off|turned off|switch off|switched off|turn on|turned on|switch on|switched on|open|opened|put away|unplug|unplugged)"
    left = re.match(rf"^(?:did|have|has) {_WHO} (?:accidentally )?(?:leave|left) (?:the |my |our |a )?(.+?) ({_STATES})$", q)
    did = re.match(rf"^(?:did|have|has) {_WHO} (?:remember to |forget to |forgotten to )?({verb}) (?:the |my |our )?(.+)$", q) \
        or re.match(rf"^(?:did|have|has) {_WHO} (?:remember to |forget to |forgotten to )?(turn(?:ed)?|switch(?:ed)?) (?:the |my |our )?(.+?) (on|off)$", q)
    if left:
        return _yes(question, left.group(1), left.group(2))
    if did:
        g = did.groups()
        verb_, thing = (f"{g[0]} {g[2]}", g[1]) if len(g) == 3 else (g[0], g[1])
        state = "off" if "off" in verb_ else "on" if verb_.endswith(" on") else "open" if verb_.startswith("open") else "locked" if verb_.startswith("lock") else \
            "unplugged" if verb_.startswith("unplug") else "closed" if verb_[:4] in ("clos", "shut") else ""
        return _yes(question, thing, state) if state else Wanted(question, f"Is the {thing} put away?", True, thing)
    there = re.match(r"^(?:is|are) there (?:still )?(?:a |an |any |some |enough )?(.+?)(?: (?:left|there|here))?$", q) or re.match(r"^do you see (?:a |an |any |some |the |my )?(.+)$", q)
    if there:
        return Wanted(question, _asked(q if q.startswith(("is", "are")) else f"is there {there.group(1)}"), True, there.group(1))
    m = re.match(rf"^(?:is|are|isn't|aren't) (?:the |my |our |his |her |their )?(.+?) (?:all )?(?:left )?({_STATES})(?: (?:in|on|at) (.+))?$", q) \
        or re.match(rf"^()(?:the |my |our )?(.+?) (?:is|are) (?:all )?({_STATES})$", q)
    if m and not re.search(r"\b(?:i|you|it|we|anyone|anybody|someone|everyone|nobody|he|she|they|that|this)\b", m.group(1) or m.group(2)):
        return _yes(question, *((m.group(1), m.group(2)) if m.group(1) else (m.group(2), m.group(3))))
    if re.match(r"^(?:is|are|do|does) ", q) and not re.match(r"^(?:is|are|do|does) (?:i|you|it|we|anyone|anybody|someone|somebody|everyone|nobody|that|this|they|he|she)\b(?! " + WEATHER + ")", q):
        return Wanted(question, _asked(q), True, re.sub(r"^(?:is|are|do|does) (?:it |the |my |our )?", "", q))
    if re.match(r"^(?:what|which|how (?:many|much|full|clean|messy|dirty|dark|bright|high|bad))\b", q) and re.search(r"\b(?:is|are|do|does)\b|'s\b", q):
        return Wanted(question, _asked(q), False, re.sub(r"^.*?(?:\bis|\bare|'s|\bdoes|\bdo|\bon|\bin) (?:the |my |our |there )?", "", q))
    return None


def _asked(q: str) -> str:
    return q[:1].upper() + q[1:] + "?"


def _yes(asked: str, thing: str, state: str) -> Wanted:
    be = "Are" if re.search(r"[^s]s$", thing) else "Is"
    if state in ("locked", "unlocked", "plugged in", "unplugged"):
        return Wanted(asked, thing=thing, state=state, note=f"A picture can’t show whether {'they’re' if be == 'Are' else 'it’s'} {state}.")
    return Wanted(asked, f"{be} the {thing} {state}?", True, thing, state)


def where(w: Wanted, cams: Sequence[Any], views: Dict[str, str], states: Dict[str, Dict[str, Any]]) -> Wanted:
    """The cameras most likely to show it: a room that's named, then what a camera is known to have in view, then
    what it sees now, then where such a thing usually is. `views`: what the resident wrote is always in view."""
    text = f" {_tidy(w.asked)} "
    known = {c.room.lower() for c in cams if c.room != "unknown"}
    has = lambda words: re.search(rf"(?<![\w'])(?:{words})(?![\w])", text) is not None  # noqa: E731
    named = [n for n in sorted({*known, *(c.name.lower() for c in cams), *(r for g in SAME_ROOM for r in g), *ROOMS}, key=len, reverse=True) if has(re.escape(n))]
    if named:
        rooms = {r for r in (_room(n, known, cams) for n in named) if r}
        w.cameras = [c.id for c in cams if c.room.lower() in rooms]
        if not w.cameras and not (named[0] == "garage" and "door" in text and any(outdoors(c.room) for c in cams)):
            w.nowhere = f"No camera covers the {named[0]}."
        elif not w.cameras:
            w.cameras = [c.id for c in cams if outdoors(c.room)]
        return w
    other = re.search(rf"(?<![\w'])(?:{OTHER_ROOM})(?![\w])", text)
    if other:
        w.nowhere = f"No camera covers the {other.group(0).strip()}."
        return w
    words = {x for x in re.findall(r"[a-z]+", text) if len(x) > 1}
    words |= {y for g in SAME_THING if words & set(g) for y in g}
    singular = {x.rstrip("s") for x in words}
    score: Dict[str, float] = {}
    for c in cams:
        view = {x.rstrip("s") for x in re.findall(r"[a-z]+", views.get(c.id, "").lower())}
        s = states.get(c.id) or {}
        now = {x.rstrip("s") for o, _ in s.get("objects", []) for x in o.lower().split()} | {k for k, _ in s.get("pets", [])}
        score[c.id] = (3 if singular & (view - {"the", "and", "with", "table"}) else 0) + (2 if s.get("online") and singular & now else 0)
        for i, (things, rooms) in enumerate(USUAL):
            if has(things):
                score[c.id] = max(score[c.id], 1.5 - .1 * rooms.index(c.room.lower()) if c.room.lower() in rooms else 1 if "out" in rooms and outdoors(c.room) else 0)
        if has(WEATHER) and outdoors(c.room):
            score[c.id] = max(score[c.id], 1.5)
    best = sorted((c for c in cams if score[c.id] > 0), key=lambda c: -score[c.id])
    w.cameras = [c.id for c in best] or ([cams[0].id] if len(cams) == 1 else [])
    return w


@dataclass
class Look:
    id: str
    camera: str
    room: str
    name: str
    taken: datetime                                  # when the picture was taken
    made: datetime
    jpeg: bytes
    reading: Optional[asyncio.Task] = None
    said: Optional[Dict[str, Any]] = None


def _odds(p: float) -> float:
    p = min(max(p, 1e-4), 1 - 1e-4)
    return math.log(p / (1 - p))


async def read(w: Wanted, jpeg: bytes, cfg: VLMConfig, client=None) -> Dict[str, Any]:
    """What the home's model makes of the picture: {"says": yes | no | unsure | missing | words | nothing, "text"}.

    Small models like to say yes, so one yes isn't taken for an answer. "Is the window open?" has to be clearly likelier
    than "Is the window closed?". And "Is there a parcel?" has to be clearly likelier than an elephant (eval/look.json)."""
    look = [prepare_image(jpeg, cfg.max_side)]
    ask = lambda q: yes_prob(look, q, provenance=Provenance.HOME, config=cfg, client=client)  # noqa: E731
    says = lambda x, text="", p=None: {"says": x, "text": text} | ({} if p is None else {"p": round(p, 3)})  # noqa: E731
    with TURNS:
        if not w.yes:
            text = await say_images(look, f"{w.question} Answer in one short sentence, only from what this picture shows. If the picture doesn't show it, answer: can't tell.",
                                    provenance=Provenance.HOME, config=cfg, client=client, max_tokens=60)
            if not text:
                return says("nothing")
            text = re.split(r"(?<=[.!?])\s", re.sub(r"[*_`\"]", "", text).strip())[0][:200]
            return says("unsure") if re.search(r"can(?:'|’)?t tell|cannot|not (?:visible|shown|clear)|unclear", text, re.I) else says("words", text)
        p, other = await ask(w.question), OPPOSITE.get(w.state)
        if p is None:
            return says("nothing")
        if other:
            q = await ask(re.sub(rf"\b{re.escape(w.state)}\?$", f"{other}?", w.question))
            apart = 0.0 if q is None else (_odds(p) - _odds(q)) / 2
            if max(p, q or 0) < SURE or abs(apart) < CLEAR:            # neither: is it there at all?
                thing = re.sub(rf"\b(?:{'|'.join(map(re.escape, ROOMS))})\b", "", w.thing).strip() or w.thing
                there = await ask(f"Is there a {thing} in this picture?")
                if there is not None and there < THERE:
                    return says("missing", thing, p)
            return says("yes" if apart >= CLEAR else "no" if apart <= -CLEAR else "unsure", p=p)
        if p >= SURE and (there := re.match(r"(?:Is|Are) there .+?((?: (?:on|in|at|under|by|near) (?:the |my )?.+)?)\?$", w.question)):
            e = await ask(f"Is there an elephant{there.group(1) or ' in this picture'}?")
            if e is not None and _odds(p) - _odds(e) < 2 * CLEAR:
                return says("unsure", p=p)
    return says("yes" if p >= SURE else "no" if p <= 1 - SURE else "unsure", p=p)


class Looks:
    """The looks of the last ten minutes, in memory."""

    def __init__(self, house):
        self.house = house
        self._all: "OrderedDict[str, Look]" = OrderedDict()

    def about(self, question: str, now: datetime) -> Optional[Dict[str, Any]]:
        """For a question the record has no answer to: where to look, if looking could answer it."""
        w = understand(question)
        if w is None:
            return None
        cams, states = self._cameras(now), {s["camera_id"]: s for s in self.house.memory.now(None, now)}
        if not cams:
            return None
        views = {cid: v.get("in_view", "") for cid, v in (self.house.household.profile().get("cameras") or {}).items()}
        w = where(w, cams, views, states)
        if not w.cameras and not w.nowhere and not (w.state or re.match(r"(?:Is|Are) there", w.question)):
            return None                                   # "is my mom coming?", "show me the rules": nothing to look at
        rooms = [{"camera": c.id, "room": c.room, "name": c.name} for c in sorted(cams, key=lambda c: (c.id not in w.cameras, w.cameras.index(c.id) if c.id in w.cameras else 0))]
        return {"question": question, "nowhere": w.nowhere, "note": w.note, "first": w.first, "camera": w.cameras[0] if w.cameras else None, "rooms": rooms}

    def offer(self, text: str, now: datetime) -> List[str]:
        """"Show me the porch", next to an answer about the porch right now."""
        on = {s["camera_id"] for s in self.house.memory.now(None, now) if s["online"]}
        rooms = sorted({c.room for c in self._cameras(now) if c.id in on and in_the(c.room) in text}, key=lambda r: text.index(in_the(r)))
        return [f"Show me the {rooms[0]}"] if rooms else []

    def _cameras(self, now: datetime) -> List[Any]:
        """The ones that may be looked through: switched on, and no house rule against recording there."""
        h = self.house
        return [c for c in h.memory.cameras() if (src := h.memory.source(c.id)) and src.enabled and not h.boundaries.recording_blocked(c.id, now)]

    async def take(self, camera: str, question: str, now: datetime) -> Look:
        """One picture from now, and the model's reading of it on its way."""
        h, c = self.house, self.house.memory.camera(camera)
        if c is None:
            raise ValueError("that camera is gone")
        if h.bridge.paused:
            raise ValueError("The cameras are switched off, so there’s nothing to see.")
        if h.boundaries.recording_blocked(c.id, now):
            raise ValueError(f"A house rule says that nothing is recorded {in_the(c.room)}, so there’s no looking there either.")
        jpeg, taken = await h.bridge.view(c.id)
        if now - taken > FRESH:
            raise ValueError(f"{c.name} hasn’t sent a picture since {h.when(utc_iso(taken), now).removeprefix('today at ')}.")
        for k in [k for k, x in self._all.items() if now - x.made > KEEP] + list(self._all)[:-(MOST - 1)]:
            self._drop(k)
        x = Look(secrets.token_urlsafe(9), c.id, c.room, c.name, taken, now, prepare_image(jpeg, 1600))
        w = understand(question) if question else None
        cfg = getattr(h.pipe, "vlm", None)
        if w is not None and w.question and cfg is not None and cfg.model and h.model["up"] is not False and h.model["has_model"] is not False:
            x.reading = asyncio.create_task(self._read(x, w, jpeg, cfg))
        self._all[x.id] = x
        return x

    async def _read(self, x: Look, w: Wanted, jpeg: bytes, cfg: VLMConfig) -> None:
        try:
            x.said = await read(w, jpeg, cfg)
        except Exception:  # noqa: BLE001 - the picture is there either way
            x.said = {"says": "nothing", "text": ""}

    def _drop(self, key: str) -> None:
        x = self._all.pop(key, None)
        if x is not None and x.reading is not None and not x.reading.done():
            x.reading.cancel()

    def get(self, key: str, now: datetime) -> Look:
        x = self._all.get(key)
        if x is None or now - x.made > KEEP:
            self._drop(key)
            raise ValueError("That look is over. Ask again to see it now.")
        return x


__all__ = ["Looks", "Look", "Wanted", "understand", "where", "read"]
