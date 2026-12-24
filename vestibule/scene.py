"""The scene: one structured, text-only description of one camera frame.

Every widget and every agent works from scenes, never from pixels. A small local model writes
the raw JSON; `normalize()` turns whatever it produced into a clean, bounded `Scene` so
downstream code (change detection, memory, sharing rules) never has to defend against model
quirks.
"""
from __future__ import annotations

import json
import re
from typing import Any, List, Optional

from pydantic import BaseModel, Field

ROOMS = ("kitchen", "living room", "bedroom", "office", "bathroom", "dining room", "hallway",
         "garage", "porch", "yard", "gym", "other", "unknown")
PET_KINDS = ("dog", "cat", "other")
LIGHTING = ("bright", "dim", "dark", "infrared", "unknown")
SENSITIVE_TOPICS = ("children", "valuables", "health")

_SENSITIVE_SYNONYMS = {
    "child": "children", "baby": "children", "babies": "children", "infant": "children",
    "kid": "children", "kids": "children", "minor": "children", "toddler": "children",
    "valuable": "valuables", "security": "valuables", "weapon": "valuables",
    "medical": "health", "medicine": "health", "medication": "health", "illness": "health",
    "injury": "health",
}

MAX_PEOPLE = 20
MAX_LIST = 25
MAX_TEXT = 120

_ROOM_SYNONYMS = {
    "lounge": "living room", "family room": "living room", "den": "living room",
    "sitting room": "living room", "tv room": "living room", "study": "office",
    "workspace": "office", "home office": "office", "doorstep": "porch", "front door": "porch",
    "entryway": "hallway", "entrance": "hallway", "corridor": "hallway", "hall": "hallway",
    "backyard": "yard", "garden": "yard", "outdoors": "yard", "outside": "yard",
    "nursery": "bedroom", "dining area": "dining room", "restaurant": "other",
}
_PET_SYNONYMS = {"puppy": "dog", "kitten": "cat", "dogs": "dog", "cats": "cat", "kitty": "cat"}
_EMPTY = {"", "none", "null", "n/a", "na", "unknown", "nothing", "no one", "nobody"}


class Pet(BaseModel):
    kind: str = "other"
    activity: str = ""
    location: str = ""


class Thing(BaseModel):
    name: str
    location: str = ""


class Food(BaseModel):
    name: str
    kcal: Optional[int] = None


class People(BaseModel):
    count: int = 0
    activities: List[str] = Field(default_factory=list)


class Scene(BaseModel):
    summary: str = ""
    people: People = Field(default_factory=People)
    pets: List[Pet] = Field(default_factory=list)
    objects: List[Thing] = Field(default_factory=list)
    food: List[Food] = Field(default_factory=list)
    room: str = "unknown"
    lighting: str = "unknown"
    sensitive: List[str] = Field(default_factory=list)

    @property
    def present(self) -> bool:
        return self.people.count > 0

    def object_names(self) -> List[str]:
        return [o.name for o in self.objects] + [f.name for f in self.food]


# ---------------------------------------------------------------- parsing model text

SCENE_KEYS = {"summary", "people", "pets", "objects", "food", "room", "lighting", "sensitive", "description"}
_TRAILING_COMMA = re.compile(r",(\s*[}\]])")


def _loads(s: str) -> Optional[dict]:
    for candidate in (s, _TRAILING_COMMA.sub(r"\1", s)):
        try:
            obj = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        return obj if isinstance(obj, dict) else None
    return None


def _scan(s: str):
    """Walk JSON text from its first '{'. Returns (end index of the balanced object or None,
    cut points [(index, closers)] where the text could be truncated and closed)."""
    stack: List[str] = []
    in_str = esc = False
    cuts = []
    for i, ch in enumerate(s):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]":
            if stack:
                stack.pop()
            if not stack:
                return i, cuts
            cuts.append((i + 1, "".join(reversed(stack))))
        elif ch == ",":
            cuts.append((i, "".join(reversed(stack))))
    return None, cuts


def extract_json(text: str, keys: Optional[set] = SCENE_KEYS) -> Optional[dict]:
    """Parse the scene object from model output.

    Tolerates markdown fences, chatter around the JSON, trailing commas, and answers cut off by
    the token limit (closed at the last complete element). Only ever returns the OUTERMOST object,
    and only if it looks like a scene (has one of `keys`; None accepts any object); a nested fragment
    is never mistaken for a whole answer.
    """
    if not text:
        return None
    t = re.sub(r"```(?:json)?", "", text).strip()
    start = t.find("{")
    if start == -1:
        return None
    s = t[start:]
    end, cuts = _scan(s)
    obj = _loads(s[:end + 1]) if end is not None else None
    if obj is None and end is None:  # truncated: close it at the latest point that parses
        for idx, closers in reversed(cuts[-40:]):
            obj = _loads(s[:idx].rstrip().rstrip(",") + closers)
            if obj is not None:
                break
    if obj is None or not isinstance(obj, dict) or (keys is not None and not (keys & set(obj))):
        return None
    return obj


# ---------------------------------------------------------------- normalization

def _text(v: Any, limit: int = MAX_TEXT) -> str:
    if v is None:
        return ""
    s = re.sub(r"\s+", " ", str(v)).strip()
    return "" if s.lower() in _EMPTY else s[:limit]


def _int(v: Any, lo: int, hi: int) -> Optional[int]:
    if isinstance(v, bool):
        return int(v)
    try:
        return max(lo, min(hi, int(round(float(v)))))
    except (TypeError, ValueError):
        if isinstance(v, str):
            m = re.search(r"\d+", v)
            if m:
                return max(lo, min(hi, int(m.group(0))))
            words = {"zero": 0, "no": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5}
            for w, n in words.items():
                if re.search(rf"\b{w}\b", v.lower()):
                    return n
        return None


def _list(v: Any) -> list:
    if v is None:
        return []
    if isinstance(v, list):
        return v[:MAX_LIST]
    return [v]


def _room(v: Any) -> str:
    s = _text(v).lower()
    if not s:
        return "unknown"
    if s in ROOMS:
        return s
    for k, r in _ROOM_SYNONYMS.items():
        if k in s:
            return r
    for r in ROOMS:
        if r in s:
            return r
    return "other"


def _lighting(v: Any) -> str:
    s = _text(v).lower()
    if not s:
        return "unknown"
    if "infra" in s or s == "ir" or "night vision" in s or "grayscale" in s:
        return "infrared"
    for k in LIGHTING:
        if k in s:
            return k
    if "low" in s or "dark" in s:
        return "dim"
    if "day" in s or "light" in s:
        return "bright"
    return "unknown"


def _pet_kind(v: Any) -> str:
    s = _text(v).lower()
    s = _PET_SYNONYMS.get(s, s)
    if "dog" in s or "puppy" in s:
        return "dog"
    if "cat" in s or "kitten" in s:
        return "cat"
    return "other" if s else "other"


_SENSITIVE_TERMS = sorted(
    [(t, t) for t in SENSITIVE_TOPICS] + list(_SENSITIVE_SYNONYMS.items()),
    key=lambda kv: len(kv[0]),
    reverse=True,
)


def _sensitive(v: Any) -> List[str]:
    if v is None:
        return []
    items: List[str] = []
    if isinstance(v, dict):
        items = [str(k) for k, val in v.items() if val]
    elif isinstance(v, str):
        items = re.split(r"[,;]+", v)
    elif isinstance(v, list):
        items = [str(x) for x in v]
    else:
        items = [str(v)]
    found = set()
    for raw in items:
        s = _text(raw).lower()
        if not s:
            continue
        if s in SENSITIVE_TOPICS:
            found.add(s)
            continue
        if s in _SENSITIVE_SYNONYMS:
            found.add(_SENSITIVE_SYNONYMS[s])
            continue
        for term, canonical in _SENSITIVE_TERMS:
            if term in s:
                found.add(canonical)
    return sorted(found)


def _dedupe(items: list, key) -> list:
    seen, out = set(), []
    for it in items:
        k = key(it)
        if k and k not in seen:
            seen.add(k)
            out.append(it)
    return out


def normalize(raw: Optional[dict]) -> Scene:
    """Turn a model's raw JSON (any shape it tends to produce) into a bounded Scene."""
    raw = raw if isinstance(raw, dict) else {}

    # People: accept {"count": n, "activities": [...]}, a bare int, or a list of person dicts.
    p = raw.get("people")
    activities: List[str] = []
    count: Optional[int] = None
    if isinstance(p, dict):
        count = _int(p.get("count"), 0, MAX_PEOPLE)
        activities = [_text(a) for a in _list(p.get("activities"))]
    elif isinstance(p, list):
        count = len(p)
        for person in p:
            activities.append(_text(person.get("activity") if isinstance(person, dict) else person))
    elif p is not None:
        count = _int(p, 0, MAX_PEOPLE)
    activities = [a for a in activities if a]
    if count is None:
        count = len(activities)
    if count == 0:
        activities = []
    activities = activities[:max(count, 3)] if count else []  # one person can be "standing" and "reading"

    pets = []
    for it in _list(raw.get("pets")):
        if isinstance(it, dict):
            pet = Pet(kind=_pet_kind(it.get("kind") or it.get("type") or it.get("name")),
                      activity=_text(it.get("activity")), location=_text(it.get("location")))
            # Small models pad the list with placeholders like {"kind": "other", "activity":
            # "not visible"}. An unnamed animal with nothing visible to report is not a pet.
            if pet.kind == "other" and (not pet.activity or "not visible" in pet.activity.lower()) \
                    and not pet.location:
                continue
            pets.append(pet)
        elif _text(it):
            pets.append(Pet(kind=_pet_kind(it)))
    if any(p.kind != "other" for p in pets):        # beside a dog, "other, on the couch" is a placeholder too
        pets = [p for p in pets if p.kind != "other" or p.activity]

    objects = []
    for it in _list(raw.get("objects")):
        if isinstance(it, dict):
            name = _text(it.get("name") or it.get("object") or it.get("item")).lower()
            if name:
                objects.append(Thing(name=name, location=_text(it.get("location") or it.get("where"))))
        elif _text(it):
            objects.append(Thing(name=_text(it).lower()))
    objects = _dedupe(objects, lambda o: (o.name, o.location.lower()))

    food = []
    for it in _list(raw.get("food")):
        if isinstance(it, dict):
            name = _text(it.get("name") or it.get("item")).lower()
            if name:
                food.append(Food(name=name, kcal=_int(it.get("kcal", it.get("calories")), 0, 5000)))
        elif _text(it):
            food.append(Food(name=_text(it).lower()))
    food = _dedupe(food, lambda f: f.name)

    return Scene(
        summary=_text(raw.get("summary") or raw.get("description"), 300),
        people=People(count=count, activities=activities),
        pets=pets,
        objects=objects,
        food=food,
        room=_room(raw.get("room") or raw.get("location")),
        lighting=_lighting(raw.get("lighting")),
        sensitive=_sensitive(raw.get("sensitive") if "sensitive" in raw else raw.get("flags")),
    )
