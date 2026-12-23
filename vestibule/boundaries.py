"""Boundaries: the resident's house rules about what may never leave Vestibule, or never be kept.

Protection 1 is that images become text locally. Protection 2 is this: rules that apply to every
agent, on top of each agent's own access, and that no grant can override.

Each rule has a scope:
- `share`  - kept in local memory, but never given to any agent
- `record` - not even stored (and for camera/room/hours rules, the frame is never sent to the model)

and an honest guarantee level:
- hard        - enforced by structure (which camera, which room, what time, presence as a whole)
- best_effort - depends on the model's description mentioning it (e.g. it must say "baby").
                Matching is deliberately broad, and the whole scene is tagged, so one mention
                anywhere withholds everything from that moment.

Agents are never told that something was withheld (that alone would reveal it). The resident
sees it in the audit log.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, time as dtime, timezone, tzinfo
from typing import Any, Dict, Iterable, List, Optional, Set

from .changes import canon_name
from .scene import People, Scene

TOPICS: Dict[str, Dict[str, Any]] = {
    "children": {
        "whole_scene": True,
        "label": "Children and babies",
        "help": "Anything mentioning a baby, child or their things (crib, stroller, high chair).",
        "words": ["baby", "babies", "infant", "newborn", "toddler", "child", "children", "kid", "kids",
                  "crib", "cot", "bassinet", "stroller", "pram", "high chair", "highchair", "diaper",
                  "nappy", "pacifier", "playpen", "baby monitor", "little boy", "little girl", "small boy",
                  "small girl", "young boy", "young girl", "son", "daughter", "boy", "girl", "teen", "teenager"],
    },
    "valuables": {
        "whole_scene": False,
        "label": "Valuables and security",
        "help": "Jewelry, cash, documents, and anything about locks, safes, alarms or weapons. Everyday things people look for (laptop, phone, keys, wallet) stay findable.",
        "words": ["jewelry", "jewellery", "necklace", "bracelet", "ring", "earring", "watch", "cash", "money",
                  "safe", "vault", "lockbox", "passport", "credit card", "checkbook", "gun", "firearm",
                  "rifle", "pistol", "ammunition", "alarm", "keypad", "security system", "door lock",
                  "spare key", "gold", "silver"],
    },
    "health": {
        "whole_scene": True,
        "label": "Health and medicine",
        "help": "Medication, medical devices, and anything that looks like illness or injury.",
        "words": ["medication", "medicine", "pill", "pills", "prescription", "inhaler", "syringe", "insulin",
                  "wheelchair", "walker", "crutches", "oxygen", "bandage", "sick", "vomit", "injury", "blood"],
    },
}

ALLOWLIST_KINDS = ("presence", "activities", "pets", "objects", "food", "workouts", "audio", "sensors", "plants")
KINDS = ("topic", "words", "rooms", "cameras", "quiet_hours", "empty_home", "allowlist")
HARD = {"rooms", "cameras", "quiet_hours", "empty_home", "allowlist"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS boundaries (
  id TEXT PRIMARY KEY, kind TEXT NOT NULL, scope TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
  params TEXT NOT NULL, created_at TEXT NOT NULL
);
"""


@dataclass
class Rule:
    id: str
    kind: str
    scope: str                      # share | record
    enabled: bool = True
    params: Dict[str, Any] = field(default_factory=dict)

    @property
    def whole_scene(self) -> bool:
        """People-related topics withhold everything from a moment that mentions them (fail safe);
        item rules (valuables, custom words) withhold just the matching items."""
        return self.kind == "topic" and TOPICS[self.params["topic"]].get("whole_scene", False)

    @property
    def guarantee(self) -> str:
        return "hard" if self.kind in HARD else "best_effort"

    def words(self) -> List[str]:
        if self.kind == "topic":
            return TOPICS[self.params["topic"]]["words"]
        if self.kind == "words":
            return [w.strip().lower() for w in self.params.get("words", []) if w.strip()]
        return []

    def short(self) -> str:
        """The rule in two or three words, for "why isn't this shared"."""
        fixed = {"rooms": "private rooms", "cameras": "private cameras", "quiet_hours": "quiet hours", "allowlist": "only what you’ve allowed",
                 "empty_home": "whether anyone is home", "words": "words you’ve chosen"}
        return fixed.get(self.kind) or self.label().lower()

    def label(self) -> str:
        p = self.params
        if self.kind == "topic":
            return TOPICS[p["topic"]]["label"]
        if self.kind == "words":
            return "Words: " + ", ".join(p.get("words", []))
        if self.kind == "rooms":
            return "Rooms: " + ", ".join(p.get("rooms", []))
        if self.kind == "cameras":
            return "Cameras: " + ", ".join(p.get("cameras", []))
        if self.kind == "quiet_hours":
            return f"Quiet hours {p.get('start')}–{p.get('end')}"
        if self.kind == "allowlist":
            cams = [str(x).strip() for x in (p.get("cameras") or []) if str(x).strip()]
            rooms = [str(x).strip() for x in (p.get("rooms") or []) if str(x).strip()]
            kinds = [str(x).strip() for x in (p.get("kinds") or []) if str(x).strip()]
            subjects = [str(x).strip() for x in (p.get("subjects") or []) if str(x).strip()]
            targets = (["all cameras"] if "*" in cams else cams) + rooms
            target = ", ".join(targets) or "selected cameras"
            sub_txt = f" ({', '.join(subjects)})" if subjects else ""
            return f"Only allow {', '.join(kinds)}{sub_txt} on {target}"
        return "Whether anyone is home"

    def to_dict(self) -> Dict[str, Any]:
        d = {"id": self.id, "kind": self.kind, "scope": self.scope, "enabled": self.enabled,
             "params": self.params, "guarantee": self.guarantee, "label": self.label(),
             "withholds": ("the whole moment" if self.whole_scene else
                           "matching items" if self.kind in ("topic", "words") else
                           "everything outside the allowlist" if self.kind == "allowlist" else
                           "everything it covers")}
        if self.kind == "topic":
            d["help"] = TOPICS[self.params["topic"]]["help"]
        return d


def _pattern(words: Iterable[str]) -> Optional[re.Pattern]:
    ws = sorted({w for w in words if w}, key=len, reverse=True)
    if not ws:
        return None
    return re.compile(r"\b(" + "|".join(re.escape(w) + r"(?:s|es)?" for w in ws) + r")\b", re.I)


def _parse_hhmm(s: str) -> dtime:
    h, m = s.split(":")
    return dtime(int(h), int(m))


def in_window(ts: datetime, start: str, end: str, tz: tzinfo) -> bool:
    t = ts.astimezone(tz).time()
    a, b = _parse_hhmm(start), _parse_hhmm(end)
    return (a <= t < b) if a <= b else (t >= a or t < b)


DEFAULT_PROFILE = [
    Rule("children", "topic", "share", True, {"topic": "children"}),
    Rule("valuables", "topic", "share", True, {"topic": "valuables"}),
    Rule("health", "topic", "share", False, {"topic": "health"}),
    Rule("empty-home", "empty_home", "share", False, {}),
    Rule("private-rooms", "rooms", "share", True, {"rooms": ["bedroom", "bathroom", "nursery"]}),
    Rule("quiet-hours", "quiet_hours", "share", False, {"start": "22:00", "end": "07:00"}),
]


class Boundaries:
    """The rule store plus the checks the pipeline and the sharing layer call."""

    def __init__(self, memory, tz: Optional[tzinfo] = None, *, seed_defaults: bool = True):
        """The default profile is installed once, the first time a home is set up. If the resident
        later deletes every rule, that choice is respected."""
        from .ask import home_tz
        self.memory = memory
        self.db = memory.db
        self.tz = tz or home_tz()
        self.db.executescript(SCHEMA)
        if not self.db.execute("SELECT 1 FROM meta WHERE key='boundaries_seeded'").fetchone():
            if seed_defaults:
                for r in DEFAULT_PROFILE:
                    self._insert(r)
            self.db.execute("INSERT INTO meta(key, value) VALUES ('boundaries_seeded', '1')")
            self.db.commit()

    # ---------------------------------------------------------------- store

    def _insert(self, r: Rule) -> None:
        self.db.execute("INSERT INTO boundaries(id, kind, scope, enabled, params, created_at) VALUES (?,?,?,?,?,?)",
                        (r.id, r.kind, r.scope, int(r.enabled), json.dumps(r.params),
                         datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")))

    def rules(self, enabled_only: bool = False) -> List[Rule]:
        rows = self.db.execute("SELECT * FROM boundaries ORDER BY created_at, rowid").fetchall()
        out = [Rule(r["id"], r["kind"], r["scope"], bool(r["enabled"]), json.loads(r["params"])) for r in rows]
        return [r for r in out if r.enabled] if enabled_only else out

    def save(self, rule: Rule) -> Rule:
        self.validate(rule)
        cur = self.db.execute("UPDATE boundaries SET kind=?, scope=?, enabled=?, params=? WHERE id=?",
                              (rule.kind, rule.scope, int(rule.enabled), json.dumps(rule.params), rule.id))
        if cur.rowcount == 0:   # an existing rule keeps its place in the list
            self._insert(rule)
        self.db.commit()
        return rule

    def delete(self, rule_id: str) -> bool:
        cur = self.db.execute("DELETE FROM boundaries WHERE id=?", (rule_id,))
        self.db.commit()
        return cur.rowcount > 0

    def reset_defaults(self) -> None:
        self.db.execute("DELETE FROM boundaries")
        for r in DEFAULT_PROFILE:
            self._insert(r)
        self.db.commit()

    @staticmethod
    def validate(r: Rule) -> None:
        if r.kind not in KINDS:
            raise ValueError(f"kind must be one of {KINDS}")
        if r.scope not in ("share", "record"):
            raise ValueError("scope must be 'share' or 'record'")
        if r.kind == "empty_home" and r.scope != "share":
            raise ValueError("'whether anyone is home' can only be a never-share rule")
        if r.kind == "topic" and r.params.get("topic") not in TOPICS:
            raise ValueError(f"topic must be one of {list(TOPICS)}")
        if r.kind == "words" and not [w for w in r.params.get("words", []) if str(w).strip()]:
            raise ValueError("add at least one word")
        if r.kind == "rooms" and not r.params.get("rooms"):
            raise ValueError("pick at least one room")
        if r.kind == "cameras" and not r.params.get("cameras"):
            raise ValueError("pick at least one camera")
        if r.kind == "quiet_hours":
            for k in ("start", "end"):
                if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(r.params.get(k, ""))):
                    raise ValueError("quiet hours need start and end like 22:00")
        if r.kind == "allowlist":
            cams = [str(x).strip() for x in (r.params.get("cameras") or []) if str(x).strip()]
            rooms = [str(x).strip().lower() for x in (r.params.get("rooms") or []) if str(x).strip()]
            if not cams and not rooms:
                raise ValueError("pick at least one camera or room")
            kinds = [str(x).strip().lower() for x in (r.params.get("kinds") or []) if str(x).strip()]
            if not kinds or not set(kinds) <= set(ALLOWLIST_KINDS):
                raise ValueError(f"allowlist kinds must be from {ALLOWLIST_KINDS}")
            if r.params.get("subjects") is not None and not isinstance(r.params.get("subjects"), list):
                raise ValueError("subjects must be a list of names")
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,40}", r.id):
            raise ValueError("rule id must be short lowercase letters, digits and dashes")

    # ---------------------------------------------------------------- checks

    def _camera_blocked(self, camera_id: str, scope: str, ts: Optional[datetime] = None,
                        rules: Optional[List[Rule]] = None, room: Optional[str] = None) -> Optional[str]:
        if room is None:
            cam = self.memory.camera(camera_id)
            room = cam.room if cam else ""
        for r in (self.rules(enabled_only=True) if rules is None else rules):
            if scope == "share" and r.scope not in ("share", "record"):
                continue
            if scope == "record" and r.scope != "record":
                continue
            if r.kind == "cameras" and camera_id in r.params.get("cameras", []):
                return r.id
            if r.kind == "rooms" and room and room.lower() in [str(x).strip().lower() for x in r.params.get("rooms", [])]:
                return r.id
            if r.kind == "quiet_hours" and ts is not None and in_window(ts, r.params["start"], r.params["end"], self.tz):
                return r.id
        return None

    def recording_blocked(self, camera_id: str, ts: datetime) -> Optional[str]:
        """Rule id that forbids even describing this camera's frame right now (no model call)."""
        return self._camera_blocked(camera_id, "record", ts)

    def _allowlist_matches_camera(self, r: Rule, camera_id: str, room: Optional[str] = None) -> bool:
        cams = [str(x).strip() for x in (r.params.get("cameras") or [])]
        if "*" in cams or camera_id in cams:
            return True
        rooms = [str(x).strip().lower() for x in (r.params.get("rooms") or [])]
        if rooms:
            if room is None:
                cam = self.memory.camera(camera_id)
                room = cam.room if cam else ""
            return room.lower() in rooms
        return False

    def has_record_allowlist(self, camera_id: str) -> bool:
        return any(
            r.kind == "allowlist" and r.scope == "record" and self._allowlist_matches_camera(r, camera_id)
            for r in self.rules(enabled_only=True)
        )

    def filter_scene_for_record(self, camera_id: str, scene: Scene) -> tuple[Scene, bool]:
        matching = [
            r for r in self.rules(enabled_only=True)
            if r.kind == "allowlist" and r.scope == "record" and self._allowlist_matches_camera(r, camera_id)
        ]
        if not matching:
            return scene, False
        allowed_kinds: Optional[Set[str]] = None
        subject_filters: List[List[str]] = []
        for r in matching:
            rk = {str(x).strip().lower() for x in (r.params.get("kinds") or []) if str(x).strip()}
            allowed_kinds = rk if allowed_kinds is None else (allowed_kinds & rk)
            subs = [str(x).strip() for x in (r.params.get("subjects") or []) if str(x).strip()]
            if subs:
                subject_filters.append(subs)
        allowed_kinds = allowed_kinds or set()

        def sub_ok(name: str) -> bool:
            return all(_subject_matches(name, subs) for subs in subject_filters)

        if "presence" not in allowed_kinds:
            people = People(count=0, activities=[])
        elif "activities" not in allowed_kinds:
            people = People(count=scene.people.count, activities=[])
        elif subject_filters:
            acts = [a for a in scene.people.activities if sub_ok(a)]
            people = People(count=scene.people.count, activities=acts)
        else:
            people = scene.people

        pets = [] if "pets" not in allowed_kinds else [
            p for p in scene.pets if not subject_filters or sub_ok(p.kind) or (p.activity and sub_ok(p.activity))
        ]
        objects = [] if "objects" not in allowed_kinds else [
            o for o in scene.objects if not subject_filters or sub_ok(o.name)
        ]
        food = [] if "food" not in allowed_kinds else [
            f for f in scene.food if not subject_filters or sub_ok(f.name)
        ]
        return scene.model_copy(update={
            "summary": "",
            "people": people,
            "pets": pets,
            "objects": objects,
            "food": food,
        }), True

    def scene_tags(self, scene: Scene) -> List[str]:
        """Ids of content rules this scene touches. Everything the model said is checked.
        Whole-scene rules tag the moment; for never-record, item rules also block storing it."""
        text = " ".join([scene.summary, *scene.people.activities,
                         *(f"{p.kind} {p.activity} {p.location}" for p in scene.pets),
                         *(f"{o.name} {o.location}" for o in scene.objects),
                         *(f.name for f in scene.food)])
        visual = set(getattr(scene, "sensitive", None) or ())
        tags = []
        for r in self.rules(enabled_only=True):
            pat = _pattern(r.words())
            kw_hit = bool(pat and pat.search(text))
            vis_hit = r.kind == "topic" and r.params.get("topic") in visual
            if kw_hit:
                tags.append(r.id)
            elif vis_hit:
                tags.append(r.id if r.whole_scene else f"{r.id}:visual")
        return tags

    def record_blocked_by_tags(self, tags: Iterable[str]) -> Optional[str]:
        rec = {r.id for r in self.rules(enabled_only=True) if r.scope == "record"}
        for t in tags:
            base = t.split(":", 1)[0]
            if base in rec:
                return base
        return None

    def share_filter(self):
        """A compiled predicate set for the sharing layer (one per request)."""
        return ShareFilter(self, self.rules(enabled_only=True))


def _subject_matches(subject: str, allowed: Iterable[str]) -> bool:
    sub = canon_name(subject)
    if not sub:
        return False
    sub_words = sub.split()
    for w in allowed:
        cw = canon_name(str(w))
        if not cw:
            continue
        if sub == cw or cw in sub_words or sub in cw.split() or (len(cw) > 3 and cw in sub):
            return True
    return False


class ShareFilter:
    def __init__(self, b: Boundaries, rules: List[Rule]):
        self.b = b
        self.rules = rules
        self.withheld: Dict[str, int] = {}
        self.held: List[Dict[str, Any]] = []      # what each of those was: {"rule", "event"} or {"rule", "now", ...}
        self.hide_presence = any(r.kind == "empty_home" for r in rules)
        self._content = [(r.id, _pattern(r.words())) for r in rules if r.kind in ("topic", "words")]
        self._tag_rules = {r.id for r in rules if r.whole_scene}
        self._allowlists = [r for r in rules if r.kind == "allowlist"]
        self._rooms = {c.id: c.room for c in b.memory.cameras()}   # looked up once, not once per fact

    def hit(self, rule_id: str, ref: Optional[Dict[str, Any]] = None) -> None:
        """Count something held back, and remember what it was for the resident's receipt."""
        self.withheld[rule_id] = self.withheld.get(rule_id, 0) + 1
        item = {"rule": rule_id, **(ref or {})}
        if ref and len(self.held) < 60 and item not in self.held:
            self.held.append(item)

    # -- which rule stops this? ("" = none)

    def camera_rule(self, camera_id: str, ts: Optional[datetime] = None) -> str:
        return self.b._camera_blocked(camera_id, "share", ts, self.rules, self._rooms.get(camera_id, "")) or ""

    def _kind_rule(self, camera_id: str, kind: str) -> str:
        for r in self._allowlists:
            if self.b._allowlist_matches_camera(r, camera_id, self._rooms.get(camera_id, "")):
                if kind not in {str(x).strip().lower() for x in (r.params.get("kinds") or [])}:
                    return r.id
        return ""

    def fact_rule(self, camera_id: str, kind: str, subject: str = "") -> str:
        rid = self._kind_rule(camera_id, kind)
        if rid or kind == "presence":
            return rid
        for r in self._allowlists:
            if self.b._allowlist_matches_camera(r, camera_id, self._rooms.get(camera_id, "")):
                subs = [str(x).strip() for x in (r.params.get("subjects") or []) if str(x).strip()]
                if subs and not _subject_matches(subject, subs):
                    return r.id
        return ""

    def text_rule(self, *parts: str, tags: Iterable[str] = ()) -> str:
        """Text is checked together with the scene tags stored with it."""
        for t in tags:
            base = t.split(":", 1)[0]
            if t.endswith(":visual") or base in self._tag_rules:
                return base
        s = " ".join(p for p in parts if p)
        return next((rid for rid, pat in self._content if pat and pat.search(s)), "")

    # -- may this be shared? (counts what isn't)

    def _ok(self, rid: str, count: bool) -> bool:
        if rid and count:
            self.hit(rid)
        return not rid

    def camera(self, camera_id: str, ts: Optional[datetime] = None, count: bool = True) -> bool:
        """True if this camera may be shared (at this time)."""
        return self._ok(self.camera_rule(camera_id, ts), count)

    def allows_kind(self, camera_id: str, kind: str, count: bool = True) -> bool:
        return self._ok(self._kind_rule(camera_id, kind), count)

    def allows_fact(self, camera_id: str, kind: str, subject: str = "", count: bool = True) -> bool:
        return self._ok(self.fact_rule(camera_id, kind, subject), count)

    def text(self, *parts: str, tags: Iterable[str] = ()) -> bool:
        """True if this text (and its stored scene tags) may be shared."""
        return self._ok(self.text_rule(*parts, tags=tags), True)

    def summary(self) -> str:
        return ", ".join(f"{k}×{v}" for k, v in sorted(self.withheld.items()))
