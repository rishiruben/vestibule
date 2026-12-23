"""Sharing rules: what each agent may know about the home, and a record of everything it asked.

A **grant** gives one agent (identified by a bearer token) a slice of the home:

- cameras: which cameras (and so rooms) it can see, or all ("*")
- kinds: which kinds of facts: presence, activities, pets, objects, food
- detail:  aggregate - home-level only ("someone is home"), no rooms, times to the hour
           summary   - per-room facts and events, exact times, deterministic wording only
           full      - everything, plus answers and recaps phrased by the local model
- history_hours: how far back it can look (0 = live state only, None = all history)
- expires_at / revoked_at

Agents never touch `Memory` directly. They get a `PolicyView`, which exposes the same read
methods but returns only what the grant allows. Answers are built from that view, so the local
model never even sees facts outside the grant: nothing can leak through a model's wording.
Every call, allowed or denied, goes into the audit log.
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Set

from .changes import canon_name
from .memory import Camera, Memory, parse_iso, utc_iso

KINDS = ("presence", "activities", "pets", "objects", "food", "workouts", "audio", "sensors", "plants")
DETAILS = ("aggregate", "summary", "full")
EVENT_KIND = {
    "arrived": "presence", "left": "presence", "people_count": "presence",
    "activity_started": "activities", "activity_stopped": "activities",
    "pet_appeared": "pets", "pet_left": "pets", "pet_activity": "pets",
    "object_appeared": "objects", "object_moved": "objects", "object_gone": "objects",
    "food_appeared": "food", "food_gone": "food",
    "sound_detected": "audio",
    "sensor_changed": "sensors",  # Home Assistant entities (homeassistant.py)
    "plant_needs_water": "plants", "plant_watered": "plants",  # plant watcher (plants.py)
    "plant_unwell": "plants", "plant_recovered": "plants",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS grants (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, token_hash TEXT NOT NULL UNIQUE,
  cameras TEXT NOT NULL, kinds TEXT NOT NULL, detail TEXT NOT NULL, history_hours REAL,
  created_at TEXT NOT NULL, expires_at TEXT, revoked_at TEXT
);
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, agent_id TEXT NOT NULL,
  tool TEXT NOT NULL, args TEXT NOT NULL, decision TEXT NOT NULL, reason TEXT, returned INTEGER
);
CREATE INDEX IF NOT EXISTS audit_ts ON audit(ts);
"""


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def clip(value: Any, text: int = 300, items: int = 20) -> Any:
    """What an agent sent, shortened for the log. Long text is cut inside the value, so what's stored
    is always valid JSON (cutting the JSON itself once left rows nothing could read)."""
    if isinstance(value, str):
        return value if len(value) <= text else value[:text] + "…"
    if isinstance(value, dict):
        return {str(k)[:60]: clip(v, text, items) for k, v in list(value.items())[:items]}
    if isinstance(value, (list, tuple, set)):
        return [clip(v, text, items) for v in list(value)[:items]]
    return value if value is None or isinstance(value, (bool, int, float)) else clip(str(value), text)


def _loads(raw: Optional[str], default: Any) -> Any:
    try:
        return json.loads(raw) if raw else default
    except ValueError:
        return default


@dataclass
class Grant:
    id: str
    name: str
    cameras: List[str]
    kinds: Set[str]
    detail: str
    history_hours: Optional[float]
    created_at: str
    expires_at: Optional[str] = None
    revoked_at: Optional[str] = None

    def active(self, now: datetime) -> bool:
        if self.revoked_at:
            return False
        return not (self.expires_at and parse_iso(self.expires_at) <= now)

    def allows_camera(self, cid: str) -> bool:
        return "*" in self.cameras or cid in self.cameras

    def describe(self, cams: List[Camera]) -> Dict[str, Any]:
        visible = [c for c in cams if self.allows_camera(c.id)]
        if self.detail == "aggregate":  # home-level access doesn't learn the home's layout either
            rooms, cam_names = ["whole home (no per-room detail)"], [f"{len(visible)} camera(s)"]
        else:
            rooms, cam_names = sorted({c.room for c in visible}), [c.name for c in visible]
        return {
            "agent": self.name,
            "rooms": rooms,
            "cameras": cam_names,
            "kinds": sorted(self.kinds),
            "detail": self.detail,
            "history": ("live state only" if self.history_hours == 0 else
                        "all history" if self.history_hours is None else f"last {self.history_hours:g} hours"),
            "expires": self.expires_at or "never",
        }


class Policy:
    """Grant store + audit log, kept in the same SQLite file as memory."""

    def __init__(self, memory: Memory):
        self.memory = memory
        self.db = memory.db
        self.db.executescript(SCHEMA)

    # ---------------------------------------------------------------- grants

    def add_grant(self, name: str, *, cameras: Iterable[str] = ("*",), kinds: Iterable[str] = ("presence",),
                  detail: str = "summary", history_hours: Optional[float] = 24,
                  expires_at: Optional[datetime] = None, now: Optional[datetime] = None) -> tuple[Grant, str]:
        """Create a grant. Returns (grant, token); the token is shown once and only its hash is stored."""
        kinds = set(kinds)
        cameras = list(cameras)
        if not kinds <= set(KINDS):
            raise ValueError(f"unknown kinds: {sorted(kinds - set(KINDS))}")
        if detail not in DETAILS:
            raise ValueError(f"detail must be one of {DETAILS}")
        known = {c.id for c in self.memory.cameras()}
        if "*" not in cameras and not set(cameras) <= known:
            raise ValueError(f"unknown cameras: {sorted(set(cameras) - known)}")
        gid = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "agent"
        base, n = gid, 2
        while self.db.execute("SELECT 1 FROM grants WHERE id=?", (gid,)).fetchone():
            gid, n = f"{base}-{n}", n + 1
        token = "vst_" + secrets.token_urlsafe(32)
        created = utc_iso(now or datetime.now(timezone.utc))
        self.db.execute(
            "INSERT INTO grants(id, name, token_hash, cameras, kinds, detail, history_hours, created_at, expires_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (gid, name, _hash(token), json.dumps(cameras), json.dumps(sorted(kinds)), detail, history_hours,
             created, utc_iso(expires_at) if expires_at else None))
        self.db.commit()
        return self.grant(gid), token

    def grant(self, gid: str) -> Optional[Grant]:
        r = self.db.execute("SELECT * FROM grants WHERE id=?", (gid,)).fetchone()
        return self._row(r) if r else None

    def grants(self) -> List[Grant]:
        return [self._row(r) for r in self.db.execute("SELECT * FROM grants ORDER BY created_at")]

    def authenticate(self, token: str, now: Optional[datetime] = None) -> Optional[Grant]:
        """The active grant for a token, or None (unknown, revoked or expired)."""
        if not token:
            return None
        r = self.db.execute("SELECT * FROM grants WHERE token_hash=?", (_hash(token),)).fetchone()
        g = self._row(r) if r else None
        return g if g and g.active(now or datetime.now(timezone.utc)) else None

    def revoke(self, gid: str, now: Optional[datetime] = None) -> bool:
        cur = self.db.execute("UPDATE grants SET revoked_at=? WHERE id=? AND revoked_at IS NULL",
                              (utc_iso(now or datetime.now(timezone.utc)), gid))
        self.db.commit()
        return cur.rowcount > 0

    @staticmethod
    def _row(r) -> Grant:
        return Grant(r["id"], r["name"], json.loads(r["cameras"]), set(json.loads(r["kinds"])), r["detail"],
                     r["history_hours"], r["created_at"], r["expires_at"], r["revoked_at"])

    # ---------------------------------------------------------------- audit

    def log(self, agent_id: str, tool: str, args: Dict[str, Any], decision: str, reason: str = "",
            returned: int = 0, now: Optional[datetime] = None) -> None:
        self.db.execute("INSERT INTO audit(ts, agent_id, tool, args, decision, reason, returned) VALUES (?,?,?,?,?,?,?)",
                        (utc_iso(now or datetime.now(timezone.utc)), agent_id, tool,
                         json.dumps(clip(args)), decision, reason[:500], returned))
        self.db.commit()

    def audit(self, agent_id: Optional[str] = None, limit: int = 100) -> List[Dict[str, Any]]:
        q, args = "SELECT * FROM audit", []
        if agent_id:
            q += " WHERE agent_id=?"; args.append(agent_id)
        q += " ORDER BY id DESC LIMIT ?"; args.append(limit)
        return [dict(r) | {"args": _loads(r["args"], {"unreadable": r["args"][:200]})} for r in self.db.execute(q, args)]

    def counts(self, since: Optional[datetime] = None) -> Dict[str, Dict[str, Any]]:
        """Per agent: how many requests, how many refused, how many had something held back, and the last one."""
        rows = self.db.execute(
            "SELECT agent_id, COUNT(*) AS calls, SUM(decision='denied') AS denied, "
            "SUM(decision='allowed' AND reason LIKE 'withheld%') AS withheld, MAX(ts) AS last FROM audit "
            "WHERE ts >= ? AND tool != 'connected' GROUP BY agent_id", (utc_iso(since) if since else "",))
        return {r["agent_id"]: {"calls": r["calls"], "denied": r["denied"] or 0, "withheld": r["withheld"] or 0,
                                "last": r["last"]} for r in rows}


@dataclass
class PolicyView:
    """Read-only memory, filtered to one grant. Same read methods as `Memory`."""
    memory: Memory
    grant: Grant
    now_ts: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    filter: Any = None  # boundaries.ShareFilter: the resident's house rules, applied on top of the grant

    @property
    def presence_hidden(self) -> bool:
        return bool(self.filter and self.filter.hide_presence)

    # -- helpers
    def _cam_ids(self, camera_ids: Optional[Iterable[str]] = None) -> List[str]:
        allowed = [c.id for c in self.cameras()]
        return allowed if camera_ids is None else [c for c in camera_ids if c in allowed]

    def earliest(self) -> Optional[datetime]:
        h = self.grant.history_hours
        if h is None:
            return None
        return self.now_ts - timedelta(hours=h)

    # -- Memory-compatible reads
    def cameras(self) -> List[Camera]:
        """Cameras this agent may know about: its grant, minus house-rule cameras/rooms (always-on
        rules only; time-based ones like quiet hours are applied per fact)."""
        out = [c for c in self.memory.cameras() if self.grant.allows_camera(c.id)]
        if self.filter is not None:
            out = [c for c in out if self.filter.camera(c.id, None, count=False)]
        return out

    def camera(self, cid: str) -> Optional[Camera]:
        return next((c for c in self.cameras() if c.id == cid), None)

    def now(self, camera_ids: Optional[Iterable[str]] = None, now_ts: Optional[datetime] = None) -> List[Dict[str, Any]]:
        k = self.grant.kinds
        f = self.filter
        out = []
        for s in self.memory.now(self._cam_ids(camera_ids), self.now_ts):
            s = dict(s)
            if f is not None:
                cid = s["camera_id"]
                if not f.camera(cid, self.now_ts):
                    continue  # house rule: this camera/room/time is never shared
                if s.get("tags") and not f.text(tags=s["tags"]):
                    s["activities"], s["objects"] = [], []  # the current scene touches a content rule
                s["objects"] = [(o, l) for o, l in s["objects"] if f.text(o, l)]
                if f.hide_presence:
                    s["people"], s["activities"] = 0, []
                if s["people"] and not f.allows_kind(cid, "presence"):
                    s["people"], s["activities"] = 0, []
                if s["activities"]:
                    if not f.allows_kind(cid, "activities"):
                        s["activities"] = []
                    else:
                        s["activities"] = [a for a in s["activities"] if f.allows_fact(cid, "activities", a)]
                if s["pets"]:
                    s["pets"] = [(pk, pa) for pk, pa in s["pets"] if f.allows_fact(cid, "pets", pk)]
                if s["objects"]:
                    s["objects"] = [(o, l) for o, l in s["objects"] if f.allows_fact(cid, "objects", o)]
            if "presence" not in k:
                s["people"] = 0
            if "activities" not in k or "presence" not in k:
                s["activities"] = []
            if "pets" not in k:
                s["pets"] = []
            if "objects" not in k:
                s["objects"] = []
            out.append(s)
        return out

    def events(self, start: Optional[datetime] = None, end: Optional[datetime] = None, *,
               camera_ids: Optional[Iterable[str]] = None, kinds: Optional[Iterable[str]] = None,
               subject: Optional[str] = None, limit: int = 500, newest_first: bool = False) -> List[Dict[str, Any]]:
        if self.grant.history_hours == 0:
            return []
        lo = self.earliest()
        if lo and (start is None or start < lo):
            start = lo
        cams = self._cam_ids(camera_ids)
        if not cams:
            return []
        allowed_kinds = [ek for ek, dk in EVENT_KIND.items() if dk in self.grant.kinds]
        if kinds is not None:
            allowed_kinds = [x for x in kinds if x in allowed_kinds]
        if not allowed_kinds:
            return []
        if self.filter is not None and self.filter.hide_presence:
            allowed_kinds = [x for x in allowed_kinds if EVENT_KIND[x] != "presence"]
        evs = self.memory.events(start, end, camera_ids=cams, kinds=allowed_kinds, subject=subject,
                                 limit=limit * 3 if self.filter is not None else limit, newest_first=newest_first)
        if self.filter is not None:
            f = self.filter
            evs = [e for e in evs if f.camera(e["camera_id"], parse_iso(e["ts"]))
                   and f.allows_fact(e["camera_id"], EVENT_KIND[e["kind"]], e["subject"])
                   and f.text(e["text"], e["subject"], e.get("detail") or "", e.get("before") or "",
                              e.get("after") or "", tags=json.loads(e.get("tags") or "[]"))][:limit]
        return evs

    def where_is(self, name: str) -> List[Dict[str, Any]]:
        if "objects" not in self.grant.kinds:
            return []
        want = canon_name(name)
        if not want:
            return []

        def match(subject: str) -> bool:
            return subject == want or want in subject.split() or subject in want.split() \
                or (len(want) > 3 and want in subject)

        hits = []
        for st in self.now():
            for obj, loc in st["objects"]:
                if match(obj):
                    ev = self.events(kinds=["object_appeared", "object_moved"], camera_ids=[st["camera_id"]],
                                     subject=obj, limit=1, newest_first=True)
                    hits.append({"object": obj, "location": loc, "camera": st["camera"], "room": st["room"],
                                 "seen_now": True, "since": ev[0]["ts"] if ev else None,
                                 "event_id": ev[0]["id"] if ev else None})
        if hits:
            return hits
        for e in self.events(kinds=["object_appeared", "object_moved", "object_gone"], limit=2000, newest_first=True):
            if match(e["subject"]):
                loc = e["before"] if e["kind"] == "object_gone" else (e["after"] or e["detail"])
                return [{"object": e["subject"], "location": loc or "", "camera": e["camera"], "room": e["room"],
                         "since": e["ts"], "seen_now": False, "last_event": e["kind"], "event_id": e["id"]}]
        return []

    def stats(self, start: datetime, end: datetime, camera_ids: Optional[Iterable[str]] = None) -> Dict[str, Any]:
        evs = self.events(start, end, camera_ids=camera_ids, limit=100000)
        count = lambda k: sum(1 for e in evs if e["kind"] == k)  # noqa: E731
        return {"events": len(evs), "arrivals": count("arrived"), "departures": count("left"),
                "activities": sorted({e["subject"] for e in evs if e["kind"] == "activity_started"}),
                "pets_seen": sorted({e["subject"] for e in evs if e["kind"] == "pet_appeared"}),
                "objects_moved": sorted({e["subject"] for e in evs if e["kind"] == "object_moved"}),
                "rooms": sorted({e["room"] for e in evs})}
