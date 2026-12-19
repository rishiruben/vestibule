"""Change detection: turn a stream of noisy per-frame scenes into a short list of real changes.

Small vision models flicker: a mug is listed in one frame and missing in the next, "sitting on the
sofa" becomes "sitting". Indexing every frame would flood memory with duplicates and phantom
events. So each scene is reduced to a set of canonical *facts*, and each fact must be seen for
`confirm_in` consecutive frames before it counts as present, and missed for `confirm_out`
consecutive frames before it counts as gone (hysteresis). Only changes to the confirmed set become
events and memory entries.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

from .scene import Scene

Fact = Tuple[str, ...]  # ("people", "2") · ("activity", "cooking") · ("pet", "dog", "sleeping") · ("object", "keys", "counter")

_ARTICLES = re.compile(r"\b(the|a|an|some|of|my|your|his|her|their)\b")
_PREPS = re.compile(r"^(on top of|in front of|next to|inside|beside|under|near|on|in|at|by)\s+")
_GENERIC_LOC = {"room", "table", "floor", "area", "side", "top", "corner", "left", "right", "center",
                "middle", "front", "back", "surface", "kitchen", "living", "bedroom", "office"}
_KEEP_PLURAL = {"glasses", "keys", "headphones", "scissors", "jeans", "shorts", "pants", "earbuds",
                "sunglasses", "tongs", "papers", "news"}

# Activity vocabulary: the first match wins, so "sitting on the sofa reading" -> "reading".
_ACTIVITIES = [
    ("sleeping", ("sleep", "asleep", "napping", "nap")),
    ("cooking", ("cook", "stir", "fry", "chop", "bak", "preparing food", "preparing a meal", "preparing meal",
                 "food prep", "making food", "making a meal", "making dinner", "making lunch", "making breakfast")),
    ("eating", ("eat", "dining", "having a meal", "lunch", "dinner", "breakfast")),
    ("drinking", ("drink",)),
    ("reading", ("read",)),
    ("working", ("laptop", "computer", "typing", "working", "desk work")),
    ("writing", ("writ", "draw", "sketch")),
    ("watching tv", ("watch", "tv", "television")),
    ("exercising", ("exercis", "workout", "squat", "push-up", "pushup", "lunge", "yoga", "stretch")),
    ("playing", ("play",)),
    ("cleaning", ("clean", "vacuum", "wash", "sweep", "mop")),
    ("talking", ("talk", "chat", "convers", "phone call")),
    ("using a phone", ("phone", "texting", "scrolling", "smartphone")),
    ("lying", ("lying", "laying", "reclin")),
    ("walking", ("walk", "passing", "moving through")),
    ("sitting", ("sit", "seated")),
    ("standing", ("stand",)),
    ("waiting", ("wait",)),
    ("resting", ("rest", "relax", "lounging", "curled")),
]


def canon_name(name: str) -> str:
    s = _ARTICLES.sub(" ", name.lower())
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    if s in _KEEP_PLURAL or s.split(" ")[-1] in _KEEP_PLURAL:
        return s
    if s.endswith("ies") and len(s) > 4:
        return s[:-3] + "y"
    if s.endswith("s") and not s.endswith("ss") and len(s) > 3:
        return s[:-1]
    return s


# Furniture and fixtures: small models list them as "objects" despite instructions, and name them
# differently frame to frame. They never move in a way residents ask about, so they never become facts.
FIXTURES = {
    "sofa", "couch", "loveseat", "armchair", "chair", "stool", "bench", "table", "desk", "bed", "crib",
    "cabinet", "cupboard", "dresser", "wardrobe", "closet", "nightstand", "drawer", "shelf", "shelves",
    "bookshelf", "bookcase", "refrigerator", "fridge", "freezer", "oven", "stove", "microwave",
    "dishwasher", "sink", "counter", "countertop", "lamp", "light", "chandelier", "ceiling", "fan",
    "window", "door", "doorway", "wall", "floor", "rug", "carpet", "mat", "curtain", "curtains", "blind",
    "blinds", "radiator", "fireplace", "mirror", "picture", "painting", "frame", "poster", "plant",
    "pillow", "cushion", "television", "tv", "monitor", "speaker", "outlet", "switch", "stairs",
    "staircase", "railing", "toilet", "bathtub", "shower", "vase", "decor", "decoration", "clock",
    "faucet", "tap", "bulb", "pendant", "hood", "backsplash", "handle", "knob",
}


def is_fixture(name: str) -> bool:
    """Judged by the head noun: "table lamp" is a lamp (fixture), "TV remote" is a remote (not)."""
    words = re.sub(r"[^a-z ]+", " ", name.lower()).split()
    return bool(words) and words[-1] in FIXTURES


def canon_location(loc: str) -> str:
    s = loc.lower()
    # Keep the first clause: "floor edge, person's hands" -> "floor edge"; "dining area and" -> "dining area".
    s = re.split(r"[,;(]|\band\b|\bor\b|\bwith\b", s)[0]
    s = re.sub(r"^(in the )?(background|foreground)( of)?\s*", "", s.strip())
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    s = _PREPS.sub("", s)
    # Keep the main surface: "kitchen counter next to the sink" -> "kitchen counter".
    s = re.split(r"\b(next to|beside|near|by|under|behind|in front of|on top of|close to)\b", s)[0]
    s = _ARTICLES.sub(" ", s)
    s = re.sub(r"\s+", " ", s).strip()
    words = s.split()
    return " ".join(words[:3])


def canon_activity(text: str) -> str:
    s = text.lower()
    for label, keys in _ACTIVITIES:
        if any(k in s for k in keys):
            return label
    words = re.sub(r"[^a-z ]+", " ", s).split()[:2]
    # "looking at the camera" -> "looking", not "looking at"
    while len(words) > 1 and words[-1] in _FILLER:
        words.pop()
    return " ".join(words)


_FILLER = {"at", "the", "a", "an", "on", "in", "to", "with", "into", "around", "by", "of", "up", "down", "out"}
# Only activities that say what someone is doing become facts. Postures and passing through ("standing",
# "sitting", "walking", "waiting") say nothing a resident or an agent would ask about, and they flicker
# frame to frame, so "someone stopped standing" filled the timeline. Words outside the vocabulary
# ("looking", "holding") are dropped for the same reason.
POSTURES = {"standing", "sitting", "lying", "walking", "waiting", "resting"}
TRACKED = {label for label, _ in _ACTIVITIES} - POSTURES


def facts(scene: Scene) -> Set[Fact]:
    out: Set[Fact] = {("people", str(scene.people.count))}
    out |= {("activity", a) for a in (canon_activity(x) for x in scene.people.activities if x) if a in TRACKED}
    # One activity per pet kind and one place per object name within a frame. Models sometimes list
    # the same dog twice ("sleeping", "resting") or one newspaper in two places; keeping both makes the
    # one-place / one-activity rule below flip between them forever. The first mention wins.
    # (Trade-off: two dogs, or two identical mugs, collapse to one.)
    seen_pets: Set[str] = set()
    for p in scene.pets:
        if p.kind not in seen_pets:
            seen_pets.add(p.kind)
            out.add(("pet", p.kind, canon_activity(p.activity) if p.activity else ""))
    seen_obj: Set[str] = set()
    for o in scene.objects:
        n = canon_name(o.name)
        if n and not is_fixture(n) and n not in seen_obj:
            seen_obj.add(n)
            out.add(("object", n, canon_location(o.location)))
    for f in scene.food:
        n = canon_name(f.name)
        if n:
            out.add(("food", n))
    return out


@dataclass
class Change:
    kind: str           # arrived · left · people_count · activity_started/stopped · pet_appeared/left/activity · object_appeared/moved/gone · food_appeared/gone
    subject: str
    detail: str = ""
    before: Optional[str] = None
    after: Optional[str] = None

    def text(self) -> str:
        return {
            "arrived": f"{self.after} {'person' if self.after == '1' else 'people'} arrived",
            "left": "everyone left",
            "people_count": f"people in view went from {self.before} to {self.after}",
            "activity_started": f"someone started {self.subject}",
            "activity_stopped": f"someone stopped {self.subject}",
            "pet_appeared": f"{self.subject} appeared" + (f", {self.detail}" if self.detail else ""),
            "pet_left": f"{self.subject} left",
            "pet_activity": f"{self.subject} went from {self.before or 'idle'} to {self.after or 'idle'}",
            "object_appeared": f"{self.subject} appeared" + (f" at {self.detail}" if self.detail else ""),
            "object_moved": f"{self.subject} moved from {self.before or 'somewhere'} to {self.after or 'somewhere'}",
            "object_gone": f"{self.subject} no longer seen" + (f" at {self.before}" if self.before else ""),
            "food_appeared": f"{self.subject} appeared",
            "food_gone": f"{self.subject} no longer seen",
            "sensor_changed": self.after or f"{self.subject} {self.detail}",
            "plant_needs_water": f"{self.subject} needs water" + (f" ({self.detail})" if self.detail else ""),
            "plant_watered": f"{self.subject} watered" + (f" ({self.detail})" if self.detail else ""),
            "plant_unwell": f"{self.subject} looks worse than usual" + (f" ({self.detail})" if self.detail else ""),
            "plant_recovered": f"{self.subject} looks like its usual self again",
        }.get(self.kind, f"{self.kind}: {self.subject}")


def diff(before: Set[Fact], after: Set[Fact]) -> List[Change]:
    """Describe the difference between two confirmed fact sets as human-meaningful changes."""
    out: List[Change] = []

    def people(fs):
        return next((int(f[1]) for f in fs if f[0] == "people"), 0)

    pb, pa = people(before), people(after)
    if pb == 0 and pa > 0:
        out.append(Change("arrived", "people", before=str(pb), after=str(pa)))
    elif pb > 0 and pa == 0:
        out.append(Change("left", "people", before=str(pb), after="0"))
    elif pb != pa:
        out.append(Change("people_count", "people", before=str(pb), after=str(pa)))

    acts_b = {f[1] for f in before if f[0] == "activity"}
    acts_a = {f[1] for f in after if f[0] == "activity"}
    if pa > 0:
        out += [Change("activity_started", a) for a in sorted(acts_a - acts_b)]
    if pb > 0 and pa > 0:
        out += [Change("activity_stopped", a) for a in sorted(acts_b - acts_a)]

    def by_key(fs, kind):
        d: Dict[str, Set[str]] = {}
        for f in fs:
            if f[0] == kind:
                d.setdefault(f[1], set()).add(f[2] if len(f) > 2 else "")
        return d

    pets_b, pets_a = by_key(before, "pet"), by_key(after, "pet")
    for k in sorted(set(pets_a) - set(pets_b)):
        out.append(Change("pet_appeared", k, detail=", ".join(sorted(x for x in pets_a[k] if x))))
    for k in sorted(set(pets_b) - set(pets_a)):
        out.append(Change("pet_left", k))
    for k in sorted(set(pets_a) & set(pets_b)):
        if pets_a[k] != pets_b[k]:
            out.append(Change("pet_activity", k, before=", ".join(sorted(x for x in pets_b[k] if x)),
                              after=", ".join(sorted(x for x in pets_a[k] if x))))

    obj_b, obj_a = by_key(before, "object"), by_key(after, "object")
    for k in sorted(set(obj_a) - set(obj_b)):
        out.append(Change("object_appeared", k, detail=", ".join(sorted(x for x in obj_a[k] if x))))
    for k in sorted(set(obj_b) - set(obj_a)):
        out.append(Change("object_gone", k, before=", ".join(sorted(x for x in obj_b[k] if x))))
    for k in sorted(set(obj_a) & set(obj_b)):
        if obj_a[k] != obj_b[k]:
            out.append(Change("object_moved", k, before=", ".join(sorted(x for x in obj_b[k] if x)),
                              after=", ".join(sorted(x for x in obj_a[k] if x))))

    food_b = {f[1] for f in before if f[0] == "food"}
    food_a = {f[1] for f in after if f[0] == "food"}
    out += [Change("food_appeared", k) for k in sorted(food_a - food_b)]
    out += [Change("food_gone", k) for k in sorted(food_b - food_a)]
    return out


@dataclass
class Tracker:
    """Per-camera hysteresis over facts."""
    confirm_in: int = 2
    confirm_out: int = 3
    object_out: Optional[int] = None  # objects drop out of small-model answers more often: default 2x confirm_out
    confirmed: Set[Fact] = field(default_factory=lambda: {("people", "0")})
    _seen: Dict[Fact, int] = field(default_factory=dict)
    _missed: Dict[Fact, int] = field(default_factory=dict)
    _moving: Dict[str, int] = field(default_factory=dict)  # object name -> frames since last pending sighting

    @staticmethod
    def _same_place(a: str, b: str) -> bool:
        """"front door step" ~ "doorstep", "counter" ~ "kitchen counter", but not "sofa" ~ "bookshelf"."""
        if not a or not b:
            return True
        if (set(a.split()) - _GENERIC_LOC) & (set(b.split()) - _GENERIC_LOC):
            return True
        aj, bj = a.replace(" ", ""), b.replace(" ", "")
        return (len(aj) > 4 and aj in bj) or (len(bj) > 4 and bj in aj)

    def _snap(self, now: Set[Fact]) -> Set[Fact]:
        """Map reworded locations onto a known one (confirmed first, then pending), so wording
        drift is neither mistaken for a move nor splits a pending move's streak."""
        out = set()
        for f in now:
            if f[0] == "object" and f not in self.confirmed:
                for pool in (self.confirmed, list(self._seen)):
                    match = next((c for c in pool if c[0] == "object" and c[1] == f[1]
                                  and self._same_place(f[2], c[2])), None)
                    if match:
                        f = match
                        break
            out.add(f)
        return out

    def update(self, scene: Scene) -> List[Change]:
        """Feed one frame's scene; return the confirmed changes it caused (usually none)."""
        now = self._snap(facts(scene))
        new_confirmed = set(self.confirmed)
        for f in now:
            self._missed.pop(f, None)
            if f not in self.confirmed:
                self._seen[f] = self._seen.get(f, 0) + 1
                need = self.confirm_in
                if self._seen[f] >= need:
                    new_confirmed.add(f)
                    self._seen.pop(f, None)
        for f in list(self._seen):
            if f not in now:
                self._seen.pop(f)  # streak broken
        # Remember objects recently seen at a new, unconfirmed spot (survives one-frame dropouts).
        pending = {f[1] for f in self._seen if f[0] == "object"} | \
                  {f[1] for f in new_confirmed - self.confirmed if f[0] == "object"}
        for name in list(self._moving):
            self._moving[name] += 1
            if self._moving[name] > self.confirm_out:
                del self._moving[name]
        for name in pending:
            self._moving[name] = 0
        for f in self.confirmed:
            if f not in now:
                self._missed[f] = self._missed.get(f, 0) + 1
                # People-count facts are exclusive: switching counts is driven by the new count's
                # streak, so drop the old count as soon as a new one is confirmed.
                need = (self.object_out or 2 * self.confirm_out) if f[0] == "object" else self.confirm_out
                if self._missed[f] >= need:
                    # An object already being confirmed at a new spot is moving, not gone: keep the
                    # old spot until the new one confirms, so it becomes one "moved" change.
                    if f[0] == "object" and f[1] in self._moving:
                        continue
                    new_confirmed.discard(f)
                    self._missed.pop(f, None)
        # Keep exactly one people fact: the newest confirmed count wins.
        ppl = [f for f in new_confirmed if f[0] == "people"]
        if len(ppl) > 1:
            newer = [f for f in ppl if f not in self.confirmed] or ppl
            for f in ppl:
                if f != newer[0]:
                    new_confirmed.discard(f)
        # A pet does one thing at a time and an object is in one place: a newly confirmed
        # activity/location replaces the old one in a single change instead of overlapping.
        # (Trade-off: two identical objects in two places collapse to the newest sighting.)
        fresh = new_confirmed - self.confirmed
        for kind in ("pet", "object"):
            for f in [f for f in fresh if f[0] == kind]:
                for old in [o for o in new_confirmed if o[0] == kind and o[1] == f[1] and o not in fresh]:
                    new_confirmed.discard(old)
                    self._missed.pop(old, None)
        if not any(f[0] == "people" for f in new_confirmed):
            new_confirmed.add(("people", "0"))
        # Activities belong to people: when the room is confirmed empty, they end with it.
        if ("people", "0") in new_confirmed and ("people", "0") in now:
            new_confirmed = {f for f in new_confirmed if f[0] != "activity"}
        changes = diff(self.confirmed, new_confirmed)
        self.confirmed = new_confirmed
        return changes
