"""The floor plan on the Home page: where each room sits, and which side the front door is on.

Nobody has to draw anything: rooms get a sensible plan from their names (a living room is bigger than
a hallway, and the entry is by the door). The resident can then move and resize rooms to match home.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

COLS = 12
MAX_ROWS = 40
MIN_W, MIN_H = 2, 2
SIDES = ("top", "right", "bottom", "left")
_WEIGHT = [("living", 4.0), ("lounge", 4.0), ("family", 4.0), ("kitchen", 3.0), ("garage", 3.0), ("yard", 3.0), ("garden", 3.0),
           ("bedroom", 2.8), ("dining", 2.4), ("office", 2.2), ("study", 2.2), ("nursery", 2.0), ("gym", 2.2), ("basement", 2.6),
           ("hall", 1.4), ("entry", 1.3), ("foyer", 1.3), ("porch", 1.4), ("front door", 1.3), ("bath", 1.3), ("laundry", 1.3), ("stairs", 1.2)]
_ENTRY = ("front door", "porch", "entry", "foyer", "hallway", "hall", "driveway")

Box = Dict[str, int]


def _weight(room: str) -> float:
    return next((w for k, w in _WEIGHT if k in room.lower()), 2.0)


def entry_room(rooms: List[str]) -> str:
    for k in _ENTRY:
        for r in rooms:
            if k in r.lower():
                return r
    return rooms[-1] if rooms else ""


def _split(rooms: List[str], x: int, y: int, w: int, h: int, out: Dict[str, Box]) -> None:
    if len(rooms) == 1:
        out[rooms[0]] = {"x": x, "y": y, "w": w, "h": h}
        return
    weights = [_weight(r) for r in rooms]
    total, run, best = sum(weights), 0.0, (9e9, 1)
    for i in range(1, len(rooms)):
        run += weights[i - 1]
        best = min(best, (abs(run - total / 2), i))
    i = best[1]
    a, b = rooms[:i], rooms[i:]
    share = sum(weights[:i]) / total
    # The entry comes last, so it ends up on the right, by the front door.
    if w >= h * 1.15:
        cut = min(max(round(w * share), MIN_W * _wide(len(a))), w - MIN_W * _wide(len(b)))
        _split(a, x, y, cut, h, out)
        _split(b, x + cut, y, w - cut, h, out)
    else:
        cut = min(max(round(h * share), MIN_H), h - MIN_H)
        _split(a, x, y, w, cut, out)
        _split(b, x, y + cut, w, h - cut, out)


def _wide(n: int) -> int:
    return 1 if n < 3 else 2


def auto(rooms: List[str]) -> Dict[str, Any]:
    rooms = list(dict.fromkeys(rooms))
    if not rooms:
        return {"rooms": {}, "door": None, "rows": 6, "cols": COLS}
    entry = entry_room(rooms)
    rest = sorted((r for r in rooms if r != entry), key=lambda r: (-_weight(r), r))
    rows = 6 if len(rooms) <= 4 else 8 if len(rooms) <= 7 else 10 if len(rooms) <= 10 else 14
    out: Dict[str, Box] = {}
    _split(rest + [entry], 0, 0, COLS, rows, out)
    return {"rooms": out, "door": {"room": entry, "side": "right"}, "rows": rows, "cols": COLS}


def _overlap(a: Box, b: Box) -> bool:
    return a["x"] < b["x"] + b["w"] and b["x"] < a["x"] + a["w"] and a["y"] < b["y"] + b["h"] and b["y"] < a["y"] + a["h"]


def check(plan: Dict[str, Any]) -> Dict[str, Any]:
    """A plan someone drew: whole squares, inside the sheet, no room on top of another."""
    rooms: Dict[str, Box] = {}
    for name, b in list((plan.get("rooms") or {}).items())[:40]:
        name = re.sub(r"\s+", " ", str(name)).strip().lower()[:40]
        try:
            box = {k: int(b[k]) for k in ("x", "y", "w", "h")}
        except (KeyError, TypeError, ValueError):
            raise ValueError(f"{name}: a room needs a position and a size")
        if not name or box["x"] < 0 or box["y"] < 0 or box["w"] < MIN_W or box["h"] < MIN_H \
                or box["x"] + box["w"] > COLS or box["y"] + box["h"] > MAX_ROWS:
            raise ValueError(f"{name or 'a room'}: that doesn't fit on the plan")
        clash = next((o for o, ob in rooms.items() if _overlap(box, ob)), None)
        if clash:
            raise ValueError(f"{name} and {clash} are on top of each other")
        rooms[name] = box
    door = plan.get("door") or None
    if door is not None:
        door = {"room": str(door.get("room", "")).lower(), "side": str(door.get("side", ""))}
        if door["room"] not in rooms or door["side"] not in SIDES:
            raise ValueError("the front door has to be on one side of a room")
    return {"rooms": rooms, "door": door, "extra": [r for r in (str(x).lower() for x in plan.get("extra") or []) if r in rooms]}


def _free_spot(rooms: Dict[str, Box], w: int = 4, h: int = 3) -> Tuple[int, int]:
    for y in range(0, MAX_ROWS):
        for x in range(0, COLS - w + 1):
            box = {"x": x, "y": y, "w": w, "h": h}
            if not any(_overlap(box, b) for b in rooms.values()):
                return x, y
    return 0, max((b["y"] + b["h"] for b in rooms.values()), default=0)


def current(saved: Optional[Dict[str, Any]], rooms: List[str]) -> Dict[str, Any]:
    """The plan to show for these rooms: the saved one with new rooms added and old ones left out, or
    an automatic one."""
    names = list(dict.fromkeys(rooms))
    if not saved or not saved.get("rooms"):
        return auto(names) | {"custom": False, "extra": []}
    extra = [r for r in saved.get("extra") or [] if r not in names]     # rooms drawn without a camera
    kept = {r: b for r, b in saved["rooms"].items() if r in names or r in extra}
    for r in names:
        if r not in kept:
            x, y = _free_spot(kept)
            kept[r] = {"x": x, "y": y, "w": 4, "h": 3}
    door = saved.get("door")
    if not door or door.get("room") not in kept:
        door = {"room": entry_room(names) or next(iter(kept), ""), "side": "right"} if kept else None
    return {"rooms": kept, "door": door, "extra": extra, "custom": True, "cols": COLS,
            "rows": max((b["y"] + b["h"] for b in kept.values()), default=6)}
