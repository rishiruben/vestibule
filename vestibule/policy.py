"""Sharing rules: what each agent may know about the home, and a record of everything it asked.

A **grant** gives one agent (identified by a bearer token) a slice of the home:

- access: for each camera (and so each room), which kinds of facts it may get. "*" is the row for
          every camera not listed, including ones added later.
- detail:  aggregate - home-level only ("someone is home"), no rooms, times to the hour
           summary   - per-room facts and events, exact times, deterministic wording only
           full      - everything, plus answers and recaps phrased by the local model
- history_hours: how far back it can look (0 = live state only, None = all history)
- expires_at / paused_at / revoked_at

On top of that, an **extra** adds access for a while ("the pets, for an hour"), usually because the
agent asked at the door (door.py) and the resident said yes. An extra keeps its own rooms, kinds and
history window, so it never widens anything else. When its time is up it simply stops counting.

The resident can also close the door: no agent gets anything until it's open again.

Agents never touch `Memory` directly. They get a `PolicyView`, which exposes the same read
methods but returns only what the grant allows. Answers are built from that view, so the local
model never even sees facts outside the grant: nothing can leak through a model's wording.
Every call, allowed or denied, goes into the audit log, with exactly what the agent was told.
"""
from __future__ import annotations

import hashlib
import copy
import json
import re
import secrets
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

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
CREATE TABLE IF NOT EXISTS grant_extras (
  id INTEGER PRIMARY KEY AUTOINCREMENT, grant_id TEXT NOT NULL REFERENCES grants(id) ON DELETE CASCADE,
  access TEXT NOT NULL, pictures TEXT NOT NULL DEFAULT '[]', detail TEXT NOT NULL DEFAULT '',
  history_hours REAL, since TEXT NOT NULL, until TEXT NOT NULL, request_id INTEGER
);
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, agent_id TEXT NOT NULL,
  tool TEXT NOT NULL, args TEXT NOT NULL, decision TEXT NOT NULL, reason TEXT, returned INTEGER
);
CREATE INDEX IF NOT EXISTS audit_ts ON audit(ts);
CREATE INDEX IF NOT EXISTS audit_agent ON audit(agent_id, ts);
"""
Access = Dict[str, Set[str]]     # camera id, or "*" for every camera not listed -> kinds of facts
REPLY_MAX = 20_000               # characters of one reply kept with the log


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


def kinds_in(access: Access, cid: str) -> Set[str]:
    """The kinds one access table gives for one camera."""
    return access[cid] if cid in access else access.get("*", set())


def _dump(access: Access) -> str:
    return json.dumps({c: sorted(k) for c, k in sorted(access.items())})


@dataclass
class Extra:
    """Access added for a while, on top of a grant."""
    id: int
    access: Access
    until: str
    since: str = ""
    detail: str = ""
    history_hours: Optional[float] = 24
    pictures: List[str] = field(default_factory=list)
    request_id: Optional[int] = None


@dataclass
class Grant:
    id: str
    name: str
    cameras: List[str]                 # every camera with at least one kind ("*" for all others)
    kinds: Set[str]                    # every kind given on at least one camera
    detail: str
    history_hours: Optional[float]
    created_at: str
    expires_at: Optional[str] = None
    revoked_at: Optional[str] = None
    access: Optional[Access] = None    # the exact table; without one it's every camera x every kind above
    paused_at: Optional[str] = None
    extras: List[Extra] = field(default_factory=list)

    def __post_init__(self):
        if self.access is None:
            self.access = {c: set(self.kinds) for c in self.cameras}

    def active(self, now: datetime) -> bool:
        if self.revoked_at:
            return False
        return not (self.expires_at and parse_iso(self.expires_at) <= now)

    def at(self, now: datetime) -> "Grant":
        """This grant as it stands at one moment: extras still running are counted, others dropped."""
        live = [x for x in self.extras if parse_iso(x.until) > now]
        g = replace(self, extras=live)
        for x in live:
            if x.detail in DETAILS and DETAILS.index(x.detail) > DETAILS.index(g.detail):
                g.detail = x.detail
        tables = [self.access or {}] + [x.access for x in live]
        g.kinds = set().union(*(k for t in tables for k in t.values())) if any(tables) else set()
        cams = {c for t in tables for c, k in t.items() if k}
        g.cameras = ["*"] if "*" in cams else sorted(cams)
        return g

    def _slices(self) -> List[Tuple[Access, Optional[float]]]:
        return [(self.access or {}, self.history_hours)] + [(x.access, x.history_hours) for x in self.extras]

    def kinds_for(self, cid: str) -> Set[str]:
        return set().union(*(kinds_in(a, cid) for a, _ in self._slices()))

    def allows(self, cid: str, kind: str) -> bool:
        return any(kind in kinds_in(a, cid) for a, _ in self._slices())

    def allows_camera(self, cid: str) -> bool:
        return bool(self.kinds_for(cid))

    def window(self, cid: str, kind: str) -> Any:
        """How far back this kind of fact from this camera may go: hours, None for everything, False
        if it isn't shared at all."""
        hrs = [h for a, h in self._slices() if kind in kinds_in(a, cid)]
        return False if not hrs else None if any(h is None for h in hrs) else max(hrs)

    def history_text(self) -> str:
        return ("live state only" if self.history_hours == 0 else
                "all history" if self.history_hours is None else f"last {self.history_hours:g} hours")

    def describe(self, cams: List[Camera]) -> Dict[str, Any]:
        visible = [c for c in cams if self.allows_camera(c.id)]
        if self.detail == "aggregate":  # home-level access doesn't learn the home's layout either
            rooms, cam_names = ["whole home (no per-room detail)"], [f"{len(visible)} camera(s)"]
        else:
            rooms, cam_names = sorted({c.room for c in visible}), [c.name for c in visible]
        out = {
            "agent": self.name,
            "rooms": rooms,
            "cameras": cam_names,
            "kinds": sorted(self.kinds),
            "detail": self.detail,
            "history": self.history_text(),
            "expires": self.expires_at or "never",
        }
        per_room: Dict[str, Set[str]] = {}
        for c in visible:
            per_room.setdefault(c.room, set()).update(self.kinds_for(c.id))
        if self.detail != "aggregate" and len({tuple(sorted(k)) for k in per_room.values()}) > 1:
            out["kinds_by_room"] = {r: sorted(k) for r, k in sorted(per_room.items())}
        if self.extras:
            out["for_now"] = [{"kinds": sorted(set().union(*x.access.values()) if x.access else set()), "until": x.until}
                              for x in self.extras]
        return out


class Policy:
    """Grant store + audit log, kept in the same SQLite file as memory."""

    def __init__(self, memory: Memory, clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.clock = clock
        self.memory = memory
        self.db = memory.db
        self.db.executescript(SCHEMA)
        self._add_columns("grants", {"access": "TEXT", "paused_at": "TEXT"})
        # What the agent was told, word for word, and what the house rules held back from it.
        self._add_columns("audit", {"reply": "TEXT NOT NULL DEFAULT ''", "held": "TEXT NOT NULL DEFAULT '[]'"})
        self.db.commit()

    def _add_columns(self, table: str, columns: Dict[str, str]) -> None:
        have = {r["name"] for r in self.db.execute(f"PRAGMA table_info({table})")}
        for name, decl in columns.items():
            if name not in have:
                self.db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")

    # ---------------------------------------------------------------- grants

    def check_access(self, access: Dict[str, Iterable[str]]) -> Access:
        """An access table with only known cameras and kinds, or ValueError."""
        known = {c.id for c in self.memory.cameras()} | {"*"}
        out = {str(c): {str(k) for k in ks} for c, ks in access.items()}
        if set(out) - known:
            raise ValueError(f"unknown cameras: {sorted(set(out) - known)}")
        bad = set().union(*out.values()) - set(KINDS) if out else set()
        if bad:
            raise ValueError(f"unknown kinds: {sorted(bad)}")
        return out

    @staticmethod
    def _detail(detail: str) -> str:
        if detail not in DETAILS:
            raise ValueError(f"detail must be one of {DETAILS}")
        return detail

    @staticmethod
    def _summary(access: Access) -> Tuple[str, str]:
        cams = {c for c, k in access.items() if k}
        return (json.dumps(["*"] if "*" in cams else sorted(cams)),
                json.dumps(sorted(set().union(*access.values()) if access else set())))

    def add_grant(self, name: str, *, cameras: Iterable[str] = ("*",), kinds: Iterable[str] = ("presence",),
                  detail: str = "summary", history_hours: Optional[float] = 24,
                  expires_at: Optional[datetime] = None, now: Optional[datetime] = None,
                  access: Optional[Dict[str, Iterable[str]]] = None) -> tuple[Grant, str]:
        """Create a grant. Returns (grant, token); the token is shown once and only its hash is stored."""
        kinds = set(kinds)
        table = self.check_access(access if access is not None else {c: kinds for c in cameras})
        self._detail(detail)
        gid = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "agent"
        base, n = gid, 2
        while self.db.execute("SELECT 1 FROM grants WHERE id=?", (gid,)).fetchone():
            gid, n = f"{base}-{n}", n + 1
        token = "vst_" + secrets.token_urlsafe(32)
        created = utc_iso(now or self.clock())
        cams_json, kinds_json = self._summary(table)
        self.db.execute(
            "INSERT INTO grants(id, name, token_hash, cameras, kinds, detail, history_hours, created_at, expires_at, access) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (gid, name, _hash(token), cams_json, kinds_json, detail, history_hours,
             created, utc_iso(expires_at) if expires_at else None, _dump(table)))
        self.db.commit()
        return self.grant(gid), token

    _KEEP = object()

    def update_grant(self, gid: str, *, name: Any = _KEEP, access: Any = _KEEP, detail: Any = _KEEP,
                     history_hours: Any = _KEEP, expires_at: Any = _KEEP) -> Grant:
        """Change an agent's access. It keeps its token, and the change counts from its next request."""
        if self.grant(gid) is None:
            raise ValueError(f"no such agent: {gid}")
        sets: Dict[str, Any] = {}
        if name is not self._KEEP:
            sets["name"] = str(name).strip()[:60]
            if not sets["name"]:
                raise ValueError("give the agent a name")
        if access is not self._KEEP:
            table = self.check_access(access)
            sets["access"] = _dump(table)
            sets["cameras"], sets["kinds"] = self._summary(table)
        if detail is not self._KEEP:
            sets["detail"] = self._detail(detail)
        if history_hours is not self._KEEP:
            if history_hours is not None and float(history_hours) < 0:
                raise ValueError("history can't be negative")
            sets["history_hours"] = None if history_hours is None else float(history_hours)
        if expires_at is not self._KEEP:
            sets["expires_at"] = utc_iso(expires_at) if expires_at else None
        if sets:
            self.db.execute(f"UPDATE grants SET {', '.join(k + '=?' for k in sets)} WHERE id=?", (*sets.values(), gid))
            self.db.commit()
        return self.grant(gid)  # type: ignore[return-value]

    def grant(self, gid: str) -> Optional[Grant]:
        r = self.db.execute("SELECT * FROM grants WHERE id=?", (gid,)).fetchone()
        return self._row(r) if r else None

    def grants(self) -> List[Grant]:
        return [self._row(r) for r in self.db.execute("SELECT * FROM grants ORDER BY created_at, rowid")]

    def authenticate(self, token: str, now: Optional[datetime] = None) -> Optional[Grant]:
        """The active grant for a token, or None (unknown, revoked or expired)."""
        if not token:
            return None
        r = self.db.execute("SELECT * FROM grants WHERE token_hash=?", (_hash(token),)).fetchone()
        g = self._row(r) if r else None
        return g if g and g.active(now or self.clock()) else None

    def revoke(self, gid: str, now: Optional[datetime] = None) -> bool:
        cur = self.db.execute("UPDATE grants SET revoked_at=? WHERE id=? AND revoked_at IS NULL",
                              (utc_iso(now or self.clock()), gid))
        self.db.execute("DELETE FROM grant_extras WHERE grant_id=?", (gid,))
        self.db.commit()
        return cur.rowcount > 0

    def pause_grant(self, gid: str, on: bool, now: Optional[datetime] = None) -> Grant:
        """A paused agent keeps its place and its token but is told nothing until it's let back in."""
        cur = self.db.execute("UPDATE grants SET paused_at=? WHERE id=? AND revoked_at IS NULL",
                              (utc_iso(now or self.clock()) if on else None, gid))
        self.db.commit()
        if cur.rowcount == 0:
            raise ValueError(f"no such agent: {gid}")
        return self.grant(gid)  # type: ignore[return-value]

    def forget_grant(self, gid: str) -> bool:
        """Remove a revoked agent from the list. Its log stays."""
        cur = self.db.execute("DELETE FROM grants WHERE id=? AND revoked_at IS NOT NULL", (gid,))
        self.db.commit()
        return cur.rowcount > 0

    def _row(self, r) -> Grant:
        raw = _loads(r["access"], None)
        extras = [self._extra(x) for x in self.db.execute(
            "SELECT * FROM grant_extras WHERE grant_id=? ORDER BY id", (r["id"],))]
        return Grant(r["id"], r["name"], json.loads(r["cameras"]), set(json.loads(r["kinds"])), r["detail"],
                     r["history_hours"], r["created_at"], r["expires_at"], r["revoked_at"],
                     {c: set(k) for c, k in raw.items()} if raw is not None else None, r["paused_at"], extras)

    # ---------------------------------------------------------------- access for a while

    @staticmethod
    def _extra(x) -> Extra:
        return Extra(x["id"], {c: set(k) for c, k in json.loads(x["access"]).items()}, x["until"], x["since"],
                     x["detail"], x["history_hours"], json.loads(x["pictures"]), x["request_id"])

    def add_extra(self, gid: str, access: Dict[str, Iterable[str]], until: datetime, *, detail: str = "",
                  history_hours: Optional[float] = 24, pictures: Iterable[str] = (), request_id: Optional[int] = None,
                  now: Optional[datetime] = None) -> int:
        """Add access until a moment in time. Returns the extra's id."""
        if self.grant(gid) is None:
            raise ValueError(f"no such agent: {gid}")
        table = self.check_access(access)
        if detail:
            self._detail(detail)
        now = now or self.clock()
        if until <= now:
            raise ValueError("the end has to be in the future")
        self.db.execute("DELETE FROM grant_extras WHERE until < ?", (utc_iso(now - timedelta(days=30)),))
        cur = self.db.execute(
            "INSERT INTO grant_extras(grant_id, access, pictures, detail, history_hours, since, until, request_id) "
            "VALUES (?,?,?,?,?,?,?,?)", (gid, _dump(table), json.dumps(sorted(set(pictures))), detail, history_hours,
                                         utc_iso(now), utc_iso(until), request_id))
        self.db.commit()
        return int(cur.lastrowid)

    def end_extra(self, extra_id: int) -> bool:
        cur = self.db.execute("DELETE FROM grant_extras WHERE id=?", (extra_id,))
        self.db.commit()
        return cur.rowcount > 0

    # ---------------------------------------------------------------- the door

    def close_door(self, until: Optional[datetime] = None, now: Optional[datetime] = None) -> None:
        """No agent is told anything until the door is open again (or until a set time)."""
        self.memory.set_meta("door", {"since": utc_iso(now or self.clock()),
                                      "until": utc_iso(until) if until else None})

    def open_door(self) -> None:
        self.memory.set_meta("door", None)

    def door(self, now: Optional[datetime] = None) -> Dict[str, Any]:
        d = self.memory.get_meta("door")
        if not isinstance(d, dict):
            return {"closed": False, "since": None, "until": None}
        if d.get("until") and parse_iso(d["until"]) <= (now or self.clock()):
            self.open_door()
            return {"closed": False, "since": None, "until": None}
        return {"closed": True, "since": d.get("since"), "until": d.get("until")}

    # ---------------------------------------------------------------- audit

    def log(self, agent_id: str, tool: str, args: Dict[str, Any], decision: str, reason: str = "",
            returned: int = 0, now: Optional[datetime] = None, reply: Any = None,
            held: Optional[List[Dict[str, Any]]] = None) -> None:
        text = json.dumps(reply, default=str) if reply is not None else ""
        if len(text) > REPLY_MAX:   # long lists are cut, never the JSON itself
            text = json.dumps(clip(reply, 2000, 40) | {"_shortened": True} if isinstance(reply, dict) else clip(reply))
        self.db.execute("INSERT INTO audit(ts, agent_id, tool, args, decision, reason, returned, reply, held) "
                        "VALUES (?,?,?,?,?,?,?,?,?)",
                        (utc_iso(now or self.clock()), agent_id, tool,
                         json.dumps(clip(args)), decision, reason[:500], returned, text, json.dumps(held or [])))
        self.db.commit()

    def audit(self, agent_id: Optional[str] = None, limit: int = 100, *, before_id: Optional[int] = None,
              since: Optional[datetime] = None) -> List[Dict[str, Any]]:
        q, args = "SELECT * FROM audit WHERE 1=1", []
        if agent_id:
            q += " AND agent_id=?"; args.append(agent_id)
        if before_id:
            q += " AND id<?"; args.append(before_id)
        if since:
            q += " AND ts>=?"; args.append(utc_iso(since))
        q += " ORDER BY id DESC LIMIT ?"; args.append(limit)
        return [dict(r) | {"args": _loads(r["args"], {"unreadable": r["args"][:200]}),
                           "reply": _loads(r["reply"], None), "held": _loads(r["held"], [])}
                for r in self.db.execute(q, args)]

    def counts(self, since: Optional[datetime] = None) -> Dict[str, Dict[str, Any]]:
        """Per agent: how many requests, how many refused, how many had something held back, and the last one."""
        rows = self.db.execute(
            "SELECT agent_id, COUNT(*) AS calls, SUM(decision='denied') AS denied, "
            "SUM(decision='allowed' AND (held != '[]' OR reason LIKE 'withheld%')) AS withheld, MAX(ts) AS last FROM audit "
            "WHERE ts >= ? AND tool != 'connected' GROUP BY agent_id", (utc_iso(since) if since else "",))
        return {r["agent_id"]: {"calls": r["calls"], "denied": r["denied"] or 0, "withheld": r["withheld"] or 0,
                                "last": r["last"]} for r in rows}

    def forget_replies(self, before: datetime) -> int:
        """Old receipts lose their contents; the line saying who asked what, and when, stays."""
        cur = self.db.execute("UPDATE audit SET reply='', held='[]' WHERE ts < ? AND (reply != '' OR held != '[]')",
                              (utc_iso(before),))
        self.db.commit()
        return cur.rowcount


# Why an agent doesn't get a fact, for the resident only ("rule:children", "history"...). "" = it does.
NOT_SHARED, TOO_OLD, HIDDEN_HOME = "not shared", "too old", "rule:empty-home"


@dataclass
class PolicyView:
    """Read-only memory, filtered to one grant. Same read methods as `Memory`."""
    memory: Memory
    grant: Grant
    now_ts: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    filter: Any = None  # boundaries.ShareFilter: the resident's house rules, applied on top of the grant

    def __post_init__(self):
        self.grant = self.grant.at(self.now_ts)

    @property
    def presence_hidden(self) -> bool:
        return bool(self.filter and self.filter.hide_presence)

    def quiet(self) -> "PolicyView":
        """The same view for looking things up on the way to an answer: what it leaves out isn't noted as held back."""
        v = copy.copy(self)
        if v.filter is not None:
            v.filter = copy.copy(v.filter)
            v.filter.withheld, v.filter.held = {}, []
        return v

    # -- helpers
    def _cam_ids(self, camera_ids: Optional[Iterable[str]] = None) -> List[str]:
        allowed = [c.id for c in self.cameras()]
        return allowed if camera_ids is None else [c for c in camera_ids if c in allowed]

    def earliest(self, cid: Optional[str] = None, kind: Optional[str] = None) -> Optional[datetime]:
        """The oldest moment this agent may know about: for one kind of fact from one camera, or
        (without them) for everything that isn't tied to a room, like documents."""
        h = self.grant.history_hours if cid is None or kind is None else self.grant.window(cid, kind)
        if h is False:
            return self.now_ts
        return None if h is None else self.now_ts - timedelta(hours=h)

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

    # One place decides whether a fact is shared. The agent's tools, the resident's "see it as this
    # agent" view and the receipts all ask here, so they can't disagree.

    def why_not_now(self, s: Dict[str, Any], part: str, subject: str = "", place: str = "") -> str:
        """Why one current fact ("people", "activity", "pet", "object") isn't shared, or ""."""
        cid, g, f = s["camera_id"], self.grant, self.filter
        kind = {"people": "presence", "activity": "activities", "pet": "pets", "object": "objects"}[part]
        if not g.allows(cid, kind) or (part == "activity" and not g.allows(cid, "presence")):
            return NOT_SHARED
        if f is None:
            return ""
        rid = f.camera_rule(cid, self.now_ts)
        if rid:
            return f"rule:{rid}"
        if part in ("people", "activity"):
            if f.hide_presence:
                return HIDDEN_HOME
            rid = f.fact_rule(cid, "presence")
            if rid:
                return f"rule:{rid}"
        if part in ("activity", "object"):
            rid = f.text_rule(subject, place, tags=[*(s.get("tags") or []), *(s.get("thing_tags") or {}).get(subject, [])])
            if rid:
                return f"rule:{rid}"
        if part != "people":
            rid = f.fact_rule(cid, kind, subject)
            if rid:
                return f"rule:{rid}"
        return ""

    def why_not(self, e: Dict[str, Any]) -> str:
        """Why one recorded event isn't shared, or ""."""
        cid, kind, f = e["camera_id"], EVENT_KIND.get(e["kind"], "objects"), self.filter
        h = self.grant.window(cid, kind)
        if h is False:
            return NOT_SHARED
        ts = parse_iso(e["ts"])
        if h == 0 or (h is not None and ts < self.now_ts - timedelta(hours=h)):
            return TOO_OLD
        if f is None:
            return ""
        if f.hide_presence and kind in ("presence", "activities"):       # "someone started reading" says someone is home
            return HIDDEN_HOME
        tags = e.get("tags") or []
        rid = (f.camera_rule(cid, ts) or f.fact_rule(cid, kind, e["subject"])
               or f.text_rule(e["text"], e["subject"], e.get("detail") or "", e.get("before") or "", e.get("after") or "",
                              tags=json.loads(tags) if isinstance(tags, str) else tags))
        return f"rule:{rid}" if rid else ""

    def _held(self, why: str, **ref: Any) -> None:
        """Note something a house rule held back (what the grant doesn't cover isn't "held back")."""
        if why.startswith("rule:") and self.filter is not None:
            self.filter.hit(why[5:], ref)

    def now(self, camera_ids: Optional[Iterable[str]] = None, now_ts: Optional[datetime] = None) -> List[Dict[str, Any]]:
        out = []
        for s in self.memory.now(self._cam_ids(camera_ids), self.now_ts):
            s = dict(s)
            cid = s["camera_id"]
            if self.filter is not None:
                rid = self.filter.camera_rule(cid, self.now_ts)
                if rid:   # house rule: this camera/room/time is never shared
                    self._held(f"rule:{rid}", now=cid)
                    continue

            def keep(part: str, subject: str = "", place: str = "") -> bool:
                why = self.why_not_now(s, part, subject, place)
                if why:
                    self._held(why, now=cid, part=part, what=subject)
                return not why

            # Decided by the rules alone, never by whether someone is there: "0 people" would be untrue, and
            # leaving the room out only when someone's in it would give them away.
            s["presence_shared"] = not self.why_not_now(s, "people")
            if s["people"] and not keep("people"):
                s["people"], s["activities"] = 0, []
            s["activities"] = [a for a in s["activities"] if keep("activity", a)]
            s["pets"] = [(k, a) for k, a in s["pets"] if keep("pet", k)]
            s["objects"] = [(o, l) for o, l in s["objects"] if keep("object", o, l)]
            del s["thing_tags"]
            out.append(s)
        return out

    def _groups(self, cams: List[str], kinds: List[str]) -> List[Tuple[List[str], List[str], Optional[float]]]:
        """Cameras, event kinds and history window that can be read with one query each."""
        by_window: Dict[Tuple[str, Any], List[str]] = {}
        for cid in cams:
            per: Dict[Any, List[str]] = {}
            for ek in kinds:
                h = self.grant.window(cid, EVENT_KIND[ek])
                if h is not False and h != 0:
                    per.setdefault(h, []).append(ek)
            for h, eks in per.items():
                by_window.setdefault((json.dumps(eks), h), []).append(cid)
        return [(cids, json.loads(eks), h) for (eks, h), cids in by_window.items()]

    def events(self, start: Optional[datetime] = None, end: Optional[datetime] = None, *,
               camera_ids: Optional[Iterable[str]] = None, kinds: Optional[Iterable[str]] = None,
               subject: Optional[str] = None, limit: int = 500, newest_first: bool = False) -> List[Dict[str, Any]]:
        wanted = [k for k in (EVENT_KIND if kinds is None else kinds) if k in EVENT_KIND]
        groups = self._groups(self._cam_ids(camera_ids), wanted)
        out: List[Dict[str, Any]] = []
        for cids, eks, h in groups:
            lo = start
            if h is not None:
                first = self.now_ts - timedelta(hours=h)
                lo = first if lo is None or lo < first else lo
            page = limit
            while True:   # house rules drop some of what comes back: read on until there's enough
                rows = self.memory.events(lo, end, camera_ids=cids, kinds=eks, subject=subject, limit=page,
                                          newest_first=newest_first)
                why = [self.why_not(e) for e in rows]
                kept = [e for e, w in zip(rows, why) if not w]
                if len(rows) < page or len(kept) >= limit:
                    break
                page *= 4
            for e, w in zip(rows, why):
                self._held(w, event=e["id"])
            out += kept
        out.sort(key=lambda e: (e["ts"], e["id"]), reverse=newest_first)
        return out[:limit]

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
            return sorted(hits, key=lambda h: h["since"] or "", reverse=True)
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
