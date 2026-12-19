"""Plant watcher: how the houseplants in view are doing, from close-ups the home's model checks now and then.

You name each plant, pick its camera, and optionally mark where it is in the picture (a box, as
fractions of the frame). About every three hours, when that room is empty and lit, the plant's close-up
goes to the home's vision model, which rates the plant from 1 (dying) to 5 (perfect) and says whether
the soil looks dry or moist. Night-vision (black and white) and dark pictures are skipped.

Small models can't judge a plant on its own: in a test on four photos, the 0.8B model called a
shrivelled succulent and two yellowing plants "healthy", but its 1-5 score was steady for the same
plant across small changes in framing and light. So each plant's score is compared with its own usual
score (the median of its first 6 checks), and a plant only counts as worse than usual when it scores at
least a point lower in two checks in a row. Soil readings also need two checks in a row that agree.

Events (kind -> what agents read, under the "plants" permission):
  plant_needs_water   "fern needs water (soil looks dry)" or "(due: every 7 days, last watered 8 days ago)"
  plant_watered       "fern watered (soil looks moist again)" or "(marked by you)"
  plant_unwell        "fern looks worse than usual (2/5, usually 3/5: leaves drooping)"
  plant_recovered     "fern looks like its usual self again"

The watering schedule is plain arithmetic and works even if the model can't judge soil at all. It
counts from the last watering: when you mark the plant watered, or when its soil goes from dry to moist.
House rules apply as for anything else, and close-ups never leave this computer.
"""
from __future__ import annotations

import io
import json
import re
import statistics
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from PIL import Image, ImageStat

from .changes import Change
from .memory import Memory, parse_iso, utc_iso

SCHEMA = """
CREATE TABLE IF NOT EXISTS plants (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, camera_id TEXT NOT NULL, box TEXT NOT NULL DEFAULT '',
  water_every_days REAL, enabled INTEGER NOT NULL DEFAULT 1,
  health TEXT NOT NULL DEFAULT '', soil TEXT NOT NULL DEFAULT '',
  usual REAL, score INTEGER, why TEXT NOT NULL DEFAULT '',
  pending TEXT NOT NULL DEFAULT '{}', last_check TEXT, last_seen TEXT, in_view INTEGER,
  last_watered TEXT, reminded_for TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS plant_checks (
  id INTEGER PRIMARY KEY AUTOINCREMENT, plant_id TEXT NOT NULL, ts TEXT NOT NULL,
  in_view INTEGER, score INTEGER, soil TEXT NOT NULL DEFAULT '', raw TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS plant_checks_plant ON plant_checks(plant_id, ts);
"""

CHECK_EVERY = timedelta(hours=3)
TICK_EVERY = timedelta(seconds=30)  # how often a camera's frames are even looked at for due plants
CONFIRM = 2                 # checks in a row that must agree before a state counts
BASELINE = 6                # checks that set a plant's usual score
MIN_BRIGHTNESS = 40.0       # mean luma of the close-up; darker than this, colours can't be judged
MIN_COLOUR = 12.0           # mean saturation; below this it's night vision (black and white)
KEEP_CHECKS_DAYS = 30
EVENT_KINDS = ("plant_needs_water", "plant_watered", "plant_unwell", "plant_recovered")
PROMPT = (
    "A close-up of a houseplant in a home. Rate the plant's health from 1 (dying: shrivelled, yellow or brown) "
    "to 5 (perfect: firm, evenly green), and look at the soil in the pot. Reply only with JSON: "
    '{"plant": bool, "health": 1-5, "why": "<a few words>", "soil": "dry" | "moist" | "wet" | "can\'t tell"}. '
    "Dry soil is pale, cracked or pulled away from the pot; moist soil is dark. "
    "If the soil is hidden, say can't tell."
)

_SOIL_WORDS = [
    ("wet", ("wet", "soggy", "waterlogged", "saturated", "soaked")),
    ("dry", ("dry", "parched", "cracked", "dusty", "thirsty")),
    ("moist", ("moist", "damp", "watered", "dark")),
]
_UNSURE = ("can't", "cant", "cannot", "unsure", "unknown", "not sure", "hidden", "not visible", "unclear")

Asker = Callable[[List[bytes], str], Awaitable[Optional[dict]]]
Box = Tuple[float, float, float, float]


def soil_class(s: Any) -> str:
    """'bone dry' -> dry, 'damp' -> moist, 'soil hidden' -> ''."""
    raw = str(s or "").strip().lower()
    if not raw or any(u in raw for u in _UNSURE):
        return ""
    toks = set(re.findall(r"[a-z]+", raw))
    for cls, words in _SOIL_WORDS:
        if toks & set(words):
            return cls
    return ""


def score(ans: dict) -> Optional[int]:
    """The model's 1-5 health score: 2, "2" or "2/5" -> 2; anything else -> None."""
    v = ans.get("health")
    if isinstance(v, bool):
        return None
    m = re.match(r"\s*([1-5])(?:\.0+)?\s*(?:/\s*5)?\s*$", str(v)) if v is not None else None
    return int(m.group(1)) if m else None


def why(ans: dict) -> str:
    return re.sub(r"\s+", " ", str(ans.get("why") or "")).strip(" .")[:80]


def in_view(ans: dict) -> Optional[bool]:
    """The model's "plant" answer: True, False, or None when it didn't say."""
    v = ans.get("plant")
    if v is None:
        return None
    if isinstance(v, str):
        return v.strip().lower() not in ("false", "no", "0", "none", "")
    return bool(v)


def parse_box(s: Any) -> Optional[Box]:
    """'0.1,0.5,0.4,0.95' or a list -> a box of frame fractions (x0, y0, x1, y1); '' -> None (whole frame)."""
    if s in (None, "", [], ()):
        return None
    try:
        vals = [float(v) for v in (s.split(",") if isinstance(s, str) else s)]
    except (TypeError, ValueError):
        raise ValueError("a box is four numbers: left, top, right, bottom, each 0 to 1") from None
    if len(vals) != 4:
        raise ValueError("a box is four numbers: left, top, right, bottom, each 0 to 1")
    x0, y0, x1, y1 = vals
    if not (0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1) or (x1 - x0) * (y1 - y0) < 0.002:
        raise ValueError("box out of range: use fractions 0 to 1 with left < right and top < bottom")
    return (x0, y0, x1, y1)


def close_up(jpeg: bytes, box: Optional[Box], *, pad: float = 0.1, out_max: int = 640) -> Tuple[bytes, float, float]:
    """The plant's part of the frame (a little margin around the box), re-encoded with no metadata,
    with its brightness and colourfulness (both 0 to 255)."""
    im = Image.open(io.BytesIO(jpeg)).convert("RGB")
    if box:
        w, h = im.size
        x0, y0, x1, y1 = box
        px, py = (x1 - x0) * pad, (y1 - y0) * pad
        im = im.crop((int(max(0, x0 - px) * w), int(max(0, y0 - py) * h),
                      int(min(1, x1 + px) * w), int(min(1, y1 + py) * h)))
    im.thumbnail((out_max, out_max))
    light = ImageStat.Stat(im.convert("L")).mean[0]
    colour = ImageStat.Stat(im.convert("HSV").getchannel("S")).mean[0]
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=88)
    return buf.getvalue(), light, colour


def lit_enough(light: float, colour: float) -> bool:
    return light >= MIN_BRIGHTNESS and colour >= MIN_COLOUR


async def look(ask: Asker, jpeg: bytes, box: Any = None) -> Dict[str, Any]:
    """One look at a picture, nothing saved: what the model said and how it was read (for trying it out)."""
    jp, light, colour = close_up(jpeg, parse_box(box))
    out: Dict[str, Any] = {"brightness": round(light, 1), "colour": round(colour, 1),
                           "lit_enough": lit_enough(light, colour)}
    if not out["lit_enough"]:
        return out
    ans = await ask([jp], PROMPT)
    out["model_said"] = ans
    if isinstance(ans, dict):
        seen = in_view(ans)
        out.update(plant_in_view=seen, score=score(ans) if seen is not False else None,
                   why=why(ans) if seen is not False else "", soil=soil_class(ans.get("soil")) if seen is not False else "")
    return out


@dataclass
class Plant:
    id: str
    name: str
    camera_id: str
    box: Optional[Box] = None
    water_every_days: Optional[float] = None
    enabled: bool = True
    health: str = ""            # "" while learning the plant's usual score, then "usual" or "worse"
    soil: str = ""
    usual: Optional[float] = None
    score: Optional[int] = None
    why: str = ""
    pending: Dict[str, Any] = field(default_factory=dict)
    last_check: Optional[str] = None
    last_seen: Optional[str] = None
    in_view: Optional[bool] = None
    last_watered: Optional[str] = None
    reminded_for: str = ""

    @classmethod
    def from_row(cls, r) -> "Plant":
        d = dict(r)
        d["box"] = tuple(json.loads(d["box"])) if d["box"] else None
        d["pending"] = json.loads(d["pending"] or "{}")
        d["enabled"] = bool(d["enabled"])
        d["in_view"] = None if d["in_view"] is None else bool(d["in_view"])
        return cls(**d)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d.pop("pending")
        d.pop("reminded_for")
        return d

    def leaves(self) -> str:
        """How the plant looks against its own usual score, in words."""
        if self.usual is None:
            return "learning what's usual"
        if self.health == "worse":
            if self.score is not None and self.score > self.usual - 1:   # one usual reading: not confirmed yet
                return f"worse than usual, maybe recovering ({self.score}/5, usually {self.usual:g}/5)"
            return f"worse than usual ({self.score}/5, usually {self.usual:g}/5" + (f": {self.why})" if self.why else ")")
        return "as usual" + (f" ({self.score}/5)" if self.score is not None else "")

    def water(self, now: datetime) -> Tuple[bool, str]:
        """Does it need water now, and why."""
        if self.soil == "dry":
            return True, "soil looks dry"
        if self.water_every_days and self.last_watered:
            ago = (now - parse_iso(self.last_watered)).total_seconds() / 86400
            if ago >= self.water_every_days:
                return True, f"due: every {self.water_every_days:g} days, last watered {int(ago)} days ago"
        return False, ""

    def next_watering(self) -> Optional[datetime]:
        if self.water_every_days and self.last_watered:
            return parse_iso(self.last_watered) + timedelta(days=self.water_every_days)
        return None


class PlantWatcher:
    def __init__(self, memory: Memory, *, ask: Optional[Asker] = None, boundaries=None, watchers=None,
                 every: timedelta = CHECK_EVERY, baseline: int = BASELINE,
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.memory, self.db = memory, memory.db
        self.ask, self.boundaries, self.watchers = ask, boundaries, watchers
        self.every, self.baseline, self.clock = every, baseline, clock
        self.error = ""             # why checks stopped (shown to the resident), e.g. a model that isn't local
        self._task = None
        self._ticked: Dict[str, datetime] = {}
        self.db.executescript(SCHEMA)
        self.db.commit()

    # --- the resident's list ----------------------------------------------------------------------
    def list(self) -> List[Plant]:
        return [Plant.from_row(r) for r in self.db.execute("SELECT * FROM plants ORDER BY name")]

    def get(self, plant_id: str) -> Optional[Plant]:
        r = self.db.execute("SELECT * FROM plants WHERE id=?", (plant_id,)).fetchone()
        return Plant.from_row(r) if r else None

    def save(self, name: str, camera_id: str, *, box: Any = None, water_every_days: Optional[float] = None,
             enabled: bool = True, plant_id: Optional[str] = None) -> Plant:
        name = re.sub(r"\s+", " ", str(name or "")).strip()[:60]
        if not name:
            raise ValueError("give the plant a name")
        if self.memory.camera(camera_id) is None:
            raise ValueError(f"unknown camera {camera_id!r}")
        b = parse_box(box)
        if water_every_days in ("", 0):
            water_every_days = None
        if water_every_days is not None:
            water_every_days = float(water_every_days)
            if not 0.5 <= water_every_days <= 120:
                raise ValueError("water every 0.5 to 120 days")
        pid = plant_id or (re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:24] or "plant") + "-" + uuid.uuid4().hex[:4]
        old = self.get(pid)
        if plant_id and old is None:
            raise ValueError(f"no such plant: {plant_id}")
        moved = old is not None and (old.camera_id != camera_id or old.box != b)
        if old is None:
            self.db.execute("INSERT INTO plants(id, name, camera_id, box, water_every_days, enabled) VALUES (?,?,?,?,?,?)",
                            (pid, name, camera_id, json.dumps(b) if b else "", water_every_days, int(enabled)))
        else:
            self.db.execute("UPDATE plants SET name=?, camera_id=?, box=?, water_every_days=?, enabled=? WHERE id=?",
                            (name, camera_id, json.dumps(b) if b else "", water_every_days, int(enabled), pid))
            if moved:  # a different spot: what was seen before says nothing about it, so its usual is learned again
                self.db.execute("UPDATE plants SET health='', soil='', usual=NULL, score=NULL, why='', pending='{}', "
                                "last_check=NULL, in_view=NULL WHERE id=?", (pid,))
                self.db.execute("DELETE FROM plant_checks WHERE plant_id=?", (pid,))
        self.db.commit()
        return self.get(pid)

    def delete(self, plant_id: str) -> bool:
        n = self.db.execute("DELETE FROM plants WHERE id=?", (plant_id,)).rowcount
        self.db.execute("DELETE FROM plant_checks WHERE plant_id=?", (plant_id,))
        self.db.commit()
        return n > 0

    def watered(self, plant_id: str, ts: Optional[datetime] = None) -> Plant:
        """The resident watered it (or says so). The soil is looked at afresh from the next check, so a
        moist reading afterwards isn't reported as a second watering."""
        p = self.get(plant_id)
        if p is None:
            raise ValueError(f"no such plant: {plant_id}")
        ts = ts or self.clock()
        pending = {k: v for k, v in p.pending.items() if k != "soil"}
        self.db.execute("UPDATE plants SET last_watered=?, soil='', pending=? WHERE id=?",
                        (utc_iso(ts), json.dumps(pending), p.id))
        self.db.commit()
        self._emit(p, ts, [Change("plant_watered", p.name, "marked by you")])
        return self.get(plant_id)

    def status(self, now: Optional[datetime] = None) -> List[Dict[str, Any]]:
        """Every plant with its room and whether it needs water (for the resident)."""
        now = now or self.clock()
        out = []
        for p in self.list():
            cam = self.memory.camera(p.camera_id)
            needs, why_ = p.water(now)
            nxt = p.next_watering()
            out.append({**p.to_dict(), "room": cam.room if cam else "", "camera": cam.name if cam else p.camera_id,
                        "leaves": p.leaves(), "needs_water": needs, "water_why": why_,
                        "next_watering": utc_iso(nxt) if nxt else None})
        return out

    # --- looking ------------------------------------------------------------------------------------
    def due(self, camera_id: str, ts: datetime) -> List[Plant]:
        out = []
        for p in self.list():
            if p.enabled and p.camera_id == camera_id:
                if p.last_check is None or ts - parse_iso(p.last_check) >= self.every:
                    out.append(p)
        return out

    def tick(self, camera_id: str, image: bytes, scene, ts: datetime) -> None:
        """Called with a camera's frames: at most every 30 seconds per camera, send reminders that are due,
        and when a plant on this camera is due a check and nobody is in the room, check it in the
        background (one camera at a time)."""
        last = self._ticked.get(camera_id)
        if last is not None and timedelta(0) <= ts - last < TICK_EVERY:
            return
        self._ticked[camera_id] = ts
        self.remind(ts)
        if self.ask is None or getattr(getattr(scene, "people", None), "count", 0) > 0:
            return
        if self._task is not None and not self._task.done():
            return
        if not self.due(camera_id, ts):
            return
        import asyncio
        try:
            self._task = asyncio.get_running_loop().create_task(self.check_camera(camera_id, image, ts))
        except RuntimeError:  # no event loop (a synchronous caller): the next frame tries again
            pass

    async def drain(self) -> None:
        if self._task is not None:
            await self._task

    async def check_camera(self, camera_id: str, image: bytes, ts: datetime) -> List[Change]:
        from .privacy import PrivacyError
        changes: List[Change] = []
        for p in self.due(camera_id, ts):
            try:
                changes += await self.check(p, image, ts)
            except PrivacyError as e:  # the model isn't on this computer: stop, and tell the resident
                self.ask, self.error = None, f"plant checks stopped: {e}"
                break
            except Exception:  # noqa: BLE001 - a failed look is retried at the next due time
                pass
        return changes

    async def check(self, p: Plant, image: bytes, ts: datetime) -> List[Change]:
        """One look at one plant. Returns the confirmed changes (already recorded as events)."""
        if self.boundaries is not None and self.boundaries.recording_blocked(p.camera_id, ts):
            return []
        jpeg, light, colour = close_up(image, p.box)
        if not lit_enough(light, colour):
            return []          # too dark, or night vision: not a check at all, so it's tried again soon
        # Counted as a check before asking, so a model that fails or times out waits for the next due time
        # instead of being asked again with every frame.
        self.db.execute("UPDATE plants SET last_check=? WHERE id=?", (utc_iso(ts), p.id))
        self.db.commit()
        ans = await self.ask([jpeg], PROMPT) if self.ask else None
        if not isinstance(ans, dict):
            self.db.commit()
            return []
        seen = in_view(ans)
        sc = score(ans) if seen is not False else None
        soil = soil_class(ans.get("soil")) if seen is not False else ""
        self.db.execute("INSERT INTO plant_checks(plant_id, ts, in_view, score, soil, raw) VALUES (?,?,?,?,?,?)",
                        (p.id, utc_iso(ts), None if seen is None else int(seen), sc, soil, json.dumps(ans)[:400]))
        self.db.execute("DELETE FROM plant_checks WHERE ts < ?", (utc_iso(ts - timedelta(days=KEEP_CHECKS_DAYS)),))
        if seen is False:
            self.db.execute("UPDATE plants SET in_view=0, pending='{}' WHERE id=?", (p.id,))
            self.db.commit()
            return []
        self.db.execute("UPDATE plants SET in_view=1, last_seen=? WHERE id=?", (utc_iso(ts), p.id))
        health, detail = "", ""
        if sc is not None:
            w = why(ans)
            self.db.execute("UPDATE plants SET score=?, why=? WHERE id=?", (sc, w, p.id))
            if p.usual is None:      # still learning this plant: its usual score is the median of its first checks
                first = [r[0] for r in self.db.execute(
                    "SELECT score FROM plant_checks WHERE plant_id=? AND score IS NOT NULL ORDER BY ts LIMIT ?",
                    (p.id, self.baseline))]
                if len(first) >= self.baseline:
                    p.usual, p.health = float(statistics.median(first)), "usual"
                    self.db.execute("UPDATE plants SET usual=?, health='usual' WHERE id=?", (p.usual, p.id))
            else:
                health = "worse" if sc <= p.usual - 1 else "usual"
                detail = f"{sc}/5, usually {p.usual:g}/5" + (f": {w}" if w else "")
        changes: List[Change] = []
        pending = dict(p.pending)
        for field_, new in (("health", health), ("soil", soil)):
            cur = getattr(p, field_)
            if not new or new == cur:
                pending.pop(field_, None)        # unsure, or the same as before: nothing to confirm
                continue
            prev = pending.get(field_)
            n = prev["n"] + 1 if prev and prev["v"] == new else 1
            if n < CONFIRM:
                pending[field_] = {"v": new, "n": n}
                continue
            pending.pop(field_, None)
            self.db.execute(f"UPDATE plants SET {field_}=? WHERE id=?", (new, p.id))
            changes += self._changes(p, field_, cur, new, ts, detail)
        self.db.execute("UPDATE plants SET pending=? WHERE id=?", (json.dumps(pending), p.id))
        self.db.commit()
        if changes:
            self._emit(p, ts, changes)
        return changes

    def _changes(self, p: Plant, field_: str, old: str, new: str, ts: datetime, detail: str = "") -> List[Change]:
        if field_ == "soil":
            if new == "dry":
                # This is the reminder for this watering: the schedule doesn't send a second one.
                self.db.execute("UPDATE plants SET reminded_for=COALESCE(last_watered, '') WHERE id=?", (p.id,))
                return [Change("plant_needs_water", p.name, "soil looks dry", before=old or None, after=new)]
            if old == "dry":
                self.db.execute("UPDATE plants SET last_watered=? WHERE id=?", (utc_iso(ts), p.id))
                return [Change("plant_watered", p.name, "soil looks moist again", before=old, after=new)]
            return []
        if new == "worse":
            return [Change("plant_unwell", p.name, detail, before=old or None, after=new)]
        if new == "usual" and old == "worse":
            return [Change("plant_recovered", p.name, "", before=old, after=new)]
        return []

    def remind(self, now: Optional[datetime] = None) -> List[Change]:
        """A plant on a schedule, past due since it was last watered: one reminder per watering."""
        now = now or self.clock()
        out = []
        for p in self.list():
            if not (p.enabled and p.water_every_days and p.last_watered) or p.reminded_for == p.last_watered:
                continue
            ago = (now - parse_iso(p.last_watered)).total_seconds() / 86400
            if ago < p.water_every_days:
                continue
            c = Change("plant_needs_water", p.name,
                       f"due: every {p.water_every_days:g} days, last watered {int(ago)} days ago")
            self.db.execute("UPDATE plants SET reminded_for=? WHERE id=?", (p.last_watered, p.id))
            self.db.commit()
            self._emit(p, now, [c])
            out.append(c)
        return out

    def _emit(self, p: Plant, ts: datetime, changes: List[Change]) -> None:
        """Record events (house rules first) and let the watchers see them."""
        tags: List[str] = []
        if self.boundaries is not None:
            if self.boundaries.recording_blocked(p.camera_id, ts):
                return
            from .scene import Scene, Thing
            tags = self.boundaries.scene_tags(Scene(summary=" ".join(c.text() for c in changes),
                                                    objects=[Thing(name=p.name, location="")]))
            if self.boundaries.record_blocked_by_tags(tags):
                return
        self.memory.add_events(p.camera_id, ts, changes, "plant check", [tags] * len(changes))
        if self.watchers is not None:
            self.watchers.evaluate(p.camera_id, changes, ts, tags=tags)
