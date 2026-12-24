"""The home's memory: a local SQLite timeline of changes, never pixels.
(The optional saved frames live apart from it, encrypted, for the resident only: see frames.py.)

- `observations`: the scene at each moment something changed (text only).
- `events`: the individual changes (arrived, keys moved, dog started eating...), each tied to the
  observation it came from. Deleting an observation deletes its events.
- `state`: each camera's current confirmed facts, so "is anyone home right now?" is one lookup and
  change tracking survives a restart.

Every query here is deterministic. Language models only phrase answers on top of these results
(see `ask.py`), so counts, times and places are never made up.
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set

from .changes import Change, Fact, canon_name
from .scene import Scene

# A camera whose things come from close-ups says so among its facts. In view there is what a close-up found and
# hasn't seen go since. It can miss that something was taken, so after this long without a word it's "last seen".
BY_CLOSEUPS: Fact = ("things", "close-ups")
THINGS_KEPT = timedelta(days=2)

SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS cameras (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, room TEXT NOT NULL DEFAULT 'unknown'
);
CREATE TABLE IF NOT EXISTS observations (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL, camera_id TEXT NOT NULL REFERENCES cameras(id) ON DELETE CASCADE,
  summary TEXT NOT NULL, scene TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS obs_ts ON observations(ts);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL, camera_id TEXT NOT NULL REFERENCES cameras(id) ON DELETE CASCADE,
  observation_id INTEGER NOT NULL REFERENCES observations(id) ON DELETE CASCADE,
  kind TEXT NOT NULL, subject TEXT NOT NULL, detail TEXT, before TEXT, after TEXT, text TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ev_ts ON events(ts);
CREATE INDEX IF NOT EXISTS ev_camera ON events(camera_id, ts);
CREATE INDEX IF NOT EXISTS ev_subject ON events(subject);
CREATE TABLE IF NOT EXISTS state (
  camera_id TEXT PRIMARY KEY REFERENCES cameras(id) ON DELETE CASCADE,
  facts TEXT NOT NULL, updated TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def utc_iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(s: str) -> datetime:
    """What utc_iso wrote, and nothing else. Called for every change on a page, so not with the slow strptime."""
    if len(s) != 20 or s[19] != "Z":
        raise ValueError(f"not a time from the record: {s[:40]!r}")
    return datetime.fromisoformat(s)


@dataclass
class Camera:
    id: str
    name: str
    room: str


SOURCES = ("browser", "snapshot", "reolink")


@dataclass
class CameraSource:
    """How frames reach Vestibule from one camera. Secrets are never stored: `secret_env` names
    environment variables (<NAME>_USER / <NAME>_PASSWORD) that hold them."""
    camera_id: str
    source: str = "browser"      # browser: pushed by a phone/browser page · snapshot: poll a JPEG URL · reolink: Reolink HTTP API
    url: str = ""
    secret_env: str = ""
    poll_s: float = 30.0
    enabled: bool = True


_CAMERA_COLUMNS = {"source": "TEXT NOT NULL DEFAULT 'browser'", "url": "TEXT NOT NULL DEFAULT ''",
                   "secret_env": "TEXT NOT NULL DEFAULT ''", "poll_s": "REAL NOT NULL DEFAULT 30",
                   "enabled": "INTEGER NOT NULL DEFAULT 1", "ingest_token_hash": "TEXT"}


class Memory:
    def __init__(self, path: str | Path = ":memory:"):
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        if str(path) != ":memory:":
            self.db.execute("PRAGMA busy_timeout=5000")  # first, so two processes opening a new file wait for each other
            self.db.execute("PRAGMA journal_mode=WAL")  # the MCP server and the ingest process share the file
        self.db.executescript(SCHEMA)
        have = {r["name"] for r in self.db.execute("PRAGMA table_info(cameras)")}
        for col, decl in _CAMERA_COLUMNS.items():
            if col not in have:
                self.db.execute(f"ALTER TABLE cameras ADD COLUMN {col} {decl}")
        # Tags: ids of the resident's content rules (boundaries) that the scene touched.
        for table in ("events", "state"):
            if "tags" not in {r["name"] for r in self.db.execute(f"PRAGMA table_info({table})")}:
                self.db.execute(f"ALTER TABLE {table} ADD COLUMN tags TEXT NOT NULL DEFAULT '[]'")
        self.db.commit()

    # ---------------------------------------------------------------- settings

    def get_meta(self, key: str, default: Any = None) -> Any:
        """One saved setting (JSON), or `default`. Shared by every process that opens this file."""
        r = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        if r is None:
            return default
        try:
            return json.loads(r["value"])
        except ValueError:
            return r["value"]

    def set_meta(self, key: str, value: Any) -> None:
        if value is None:
            self.db.execute("DELETE FROM meta WHERE key=?", (key,))
        else:
            self.db.execute("INSERT INTO meta(key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                            (key, json.dumps(value)))
        self.db.commit()

    # ---------------------------------------------------------------- camera sources

    def set_source(self, camera_id: str, source: str = "browser", *, url: str = "", secret_env: str = "",
                   poll_s: float = 30.0, enabled: bool = True) -> CameraSource:
        if source not in SOURCES:
            raise ValueError(f"source must be one of {SOURCES}")
        if source != "browser" and not url:
            raise ValueError(f"a {source} camera needs a url")
        if secret_env and not re.fullmatch(r"[A-Z][A-Z0-9_]*", secret_env):
            raise ValueError("secret_env must be an environment variable name like VESTIBULE_CAM_LIVING")
        cur = self.db.execute("UPDATE cameras SET source=?, url=?, secret_env=?, poll_s=?, enabled=? WHERE id=?",
                              (source, url, secret_env, max(2.0, float(poll_s)), int(enabled), camera_id))
        if cur.rowcount == 0:
            raise ValueError(f"unknown camera {camera_id}")
        self.db.commit()
        return self.source(camera_id)  # type: ignore[return-value]

    def source(self, camera_id: str) -> Optional[CameraSource]:
        r = self.db.execute("SELECT * FROM cameras WHERE id=?", (camera_id,)).fetchone()
        if not r:
            return None
        return CameraSource(r["id"], r["source"], r["url"], r["secret_env"], r["poll_s"], bool(r["enabled"]))

    def sources(self) -> List[CameraSource]:
        return [s for c in self.cameras() if (s := self.source(c.id))]

    def set_enabled(self, camera_id: str, enabled: bool) -> None:
        self.db.execute("UPDATE cameras SET enabled=? WHERE id=?", (int(enabled), camera_id))
        self.db.commit()

    def issue_ingest_token(self, camera_id: str) -> str:
        """A token that lets one browser/phone push frames for this camera (and nothing else)."""
        if not self.camera(camera_id):
            raise ValueError(f"unknown camera {camera_id}")
        token = "cam_" + secrets.token_urlsafe(24)
        self.db.execute("UPDATE cameras SET ingest_token_hash=? WHERE id=?",
                        (hashlib.sha256(token.encode()).hexdigest(), camera_id))
        self.db.commit()
        return token

    def check_ingest_token(self, camera_id: str, token: str) -> bool:
        r = self.db.execute("SELECT ingest_token_hash FROM cameras WHERE id=?", (camera_id,)).fetchone()
        if not r or not r["ingest_token_hash"] or not token:
            return False
        return secrets.compare_digest(r["ingest_token_hash"], hashlib.sha256(token.encode()).hexdigest())

    # ---------------------------------------------------------------- cameras

    def add_camera(self, id: str, name: str, room: str = "unknown") -> Camera:
        self.db.execute("INSERT INTO cameras(id, name, room) VALUES (?,?,?) "
                        "ON CONFLICT(id) DO UPDATE SET name=excluded.name, room=excluded.room",
                        (id, name, room))
        self.db.commit()
        return Camera(id, name, room)

    def cameras(self) -> List[Camera]:
        return [Camera(r["id"], r["name"], r["room"]) for r in self.db.execute("SELECT * FROM cameras ORDER BY id")]

    def camera(self, id: str) -> Optional[Camera]:
        r = self.db.execute("SELECT * FROM cameras WHERE id=?", (id,)).fetchone()
        return Camera(r["id"], r["name"], r["room"]) if r else None

    # ---------------------------------------------------------------- writing

    def record(self, camera_id: str, ts: datetime, scene: Scene, changes: List[Change],
               confirmed: Set[Fact], tags: Iterable[str] = (),
               change_tags: Optional[List[Iterable[str]]] = None) -> Optional[int]:
        """Store the camera's new confirmed state; if anything changed, store the scene and events.
        `tags` label the scene; `change_tags` (aligned with `changes`) label individual events."""
        t = utc_iso(ts)
        tags = sorted(set(tags))
        tag_json = json.dumps(tags)
        self.db.execute("INSERT INTO state(camera_id, facts, updated, tags) VALUES (?,?,?,?) "
                        "ON CONFLICT(camera_id) DO UPDATE SET facts=excluded.facts, updated=excluded.updated, "
                        "tags=excluded.tags", (camera_id, json.dumps(sorted(map(list, confirmed))), t, tag_json))
        obs_id = None
        if changes:
            cur = self.db.execute("INSERT INTO observations(ts, camera_id, summary, scene) VALUES (?,?,?,?)",
                                  (t, camera_id, scene.summary or "; ".join(c.text() for c in changes),
                                   scene.model_dump_json()))
            obs_id = cur.lastrowid
            self.db.executemany(
                "INSERT INTO events(ts, camera_id, observation_id, kind, subject, detail, before, after, text, tags) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                [(t, camera_id, obs_id, c.kind, c.subject, c.detail, c.before, c.after, c.text(),
                  json.dumps(sorted(set(tags) | set(change_tags[i] if change_tags else ()))))
                 for i, c in enumerate(changes)])
        self.db.commit()
        return obs_id

    def load_state(self, camera_id: str) -> Optional[Set[Fact]]:
        r = self.db.execute("SELECT facts FROM state WHERE camera_id=?", (camera_id,)).fetchone()
        return {tuple(f) for f in json.loads(r["facts"])} if r else None

    def forget(self, *, before: Optional[datetime] = None, observation_id: Optional[int] = None) -> int:
        """Delete memories (and their events). Returns how many observations were removed."""
        if observation_id is not None:
            cur = self.db.execute("DELETE FROM observations WHERE id=?", (observation_id,))
        elif before is not None:
            cur = self.db.execute("DELETE FROM observations WHERE ts < ?", (utc_iso(before),))
        else:
            raise ValueError("forget() needs before= or observation_id=")
        self.db.commit()
        return cur.rowcount

    # ---------------------------------------------------------------- reading

    def online(self, camera_id: str, updated: Optional[str], now: Optional[datetime] = None) -> bool:
        """A camera is online if it sent anything recently: a phone page pings at least every 30 s,
        a polled camera every poll interval. A stopped camera must not look like an unchanged room."""
        if not updated:
            return False
        src = self.source(camera_id)
        limit = 120.0 if src is None or src.source == "browser" else max(120.0, 3 * src.poll_s)
        now = now or datetime.now(timezone.utc)
        return (now - parse_iso(updated)).total_seconds() <= limit

    def now(self, camera_ids: Optional[Iterable[str]] = None, now_ts: Optional[datetime] = None) -> List[Dict[str, Any]]:
        """Current confirmed state per camera: people, activities, pets, objects, and whether it's online."""
        cams = {c.id: c for c in self.cameras()}
        ids = list(camera_ids) if camera_ids is not None else list(cams)
        out = []
        for cid in ids:
            r = self.db.execute("SELECT facts, updated, tags FROM state WHERE camera_id=?", (cid,)).fetchone()
            facts = [tuple(f) for f in json.loads(r["facts"])] if r else []
            found = self._put_down(cid, r["updated"]) if BY_CLOSEUPS in facts else {}
            cam = cams.get(cid)
            out.append({
                "camera_id": cid, "camera": cam.name if cam else cid, "room": cam.room if cam else "unknown",
                "updated": r["updated"] if r else None,
                "people": next((int(f[1]) for f in facts if f[0] == "people"), 0),
                "activities": sorted(f[1] for f in facts if f[0] == "activity"),
                "pets": sorted({(f[1], f[2]) for f in facts if f[0] == "pet"}),
                "objects": sorted({(f[1], f[2]) for f in facts if f[0] == "object"} | {(o, e["after"] or e["detail"] or "") for o, e in found.items()}),
                "tags": json.loads(r["tags"]) if r else [],
                "thing_tags": {o: json.loads(e["tags"] or "[]") for o, e in found.items()},   # what a house rule may hide it by
                "online": self.online(cid, r["updated"] if r else None, now_ts),
                "presence_shared": True,   # a policy view says False where an agent mustn't know who's there
            })
        return out

    def _put_down(self, camera_id: str, updated: str) -> Dict[str, Any]:
        """The things close-ups found on this camera and haven't seen go, by name. In a drawer isn't in view."""
        last: Dict[str, Any] = {}
        for e in self.db.execute("SELECT subject, kind, detail, after, tags FROM events WHERE camera_id=? AND ts >= ? AND kind IN "
                                 "('object_appeared','object_moved','object_gone') ORDER BY ts, id", (camera_id, utc_iso(parse_iso(updated) - THINGS_KEPT))):
            last[e["subject"]] = e
        return {o: e for o, e in last.items() if e["kind"] != "object_gone" and "(put away)" not in (e["detail"] or "")}

    def add_events(self, camera_id: str, ts: datetime, changes: List[Change], summary: str,
                   change_tags: Optional[List[Iterable[str]]] = None) -> Optional[int]:
        """Events that don't come from describing a frame (the resident answered a question). The camera's
        live state is left alone."""
        if not changes:
            return None
        t = utc_iso(ts)
        cur = self.db.execute("INSERT INTO observations(ts, camera_id, summary, scene) VALUES (?,?,?,?)",
                              (t, camera_id, summary, "{}"))
        obs_id = cur.lastrowid
        self.db.executemany(
            "INSERT INTO events(ts, camera_id, observation_id, kind, subject, detail, before, after, text, tags) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            [(t, camera_id, obs_id, c.kind, c.subject, c.detail, c.before, c.after, c.text(),
              json.dumps(sorted(set(change_tags[i]) if change_tags else [])))
             for i, c in enumerate(changes)])
        self.db.commit()
        return obs_id

    def events(self, start: Optional[datetime] = None, end: Optional[datetime] = None, *,
               camera_ids: Optional[Iterable[str]] = None, kinds: Optional[Iterable[str]] = None,
               subject: Optional[str] = None, limit: int = 500, newest_first: bool = False) -> List[Dict[str, Any]]:
        q = ("SELECT e.*, c.name AS camera, c.room AS room FROM events e JOIN cameras c ON c.id = e.camera_id "
             "WHERE 1=1")
        args: List[Any] = []
        if start:
            q += " AND e.ts >= ?"; args.append(utc_iso(start))
        if end:
            q += " AND e.ts < ?"; args.append(utc_iso(end))
        if camera_ids is not None:
            ids = list(camera_ids)
            q += f" AND e.camera_id IN ({','.join('?' * len(ids))})"; args += ids
        if kinds is not None:
            ks = list(kinds)
            q += f" AND e.kind IN ({','.join('?' * len(ks))})"; args += ks
        if subject:
            q += " AND e.subject = ?"; args.append(subject)
        q += f" ORDER BY e.ts {'DESC' if newest_first else 'ASC'}, e.id {'DESC' if newest_first else 'ASC'} LIMIT ?"
        args.append(limit)
        return [dict(r) for r in self.db.execute(q, args)]

    def where_is(self, name: str) -> List[Dict[str, Any]]:
        """Where an object is now (if a camera currently sees it), else where it was last seen."""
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
                    # When it arrived there: the latest appear/move event for it on this camera.
                    ev = self.db.execute(
                        "SELECT ts, id FROM events WHERE subject=? AND camera_id=? AND kind IN ('object_appeared','object_moved') "
                        "ORDER BY ts DESC, id DESC LIMIT 1", (obj, st["camera_id"])).fetchone()
                    hits.append({"object": obj, "location": loc, "camera": st["camera"], "room": st["room"], "seen_now": True,
                                 "updated": st["updated"], "since": ev["ts"] if ev else None, "event_id": ev["id"] if ev else None})
        if hits:
            return sorted(hits, key=lambda h: h["since"] or "", reverse=True)      # carried to another room: the latest word counts
        rows = self.db.execute(
            "SELECT e.*, c.name AS camera, c.room AS room FROM events e JOIN cameras c ON c.id=e.camera_id "
            "WHERE e.kind IN ('object_appeared','object_moved','object_gone') ORDER BY e.ts DESC, e.id DESC").fetchall()
        for r in rows:
            if match(r["subject"]):
                loc = r["before"] if r["kind"] == "object_gone" else (r["after"] or r["detail"])
                return [{"object": r["subject"], "location": loc or "", "camera": r["camera"], "room": r["room"],
                         "since": r["ts"], "seen_now": False, "last_event": r["kind"], "event_id": r["id"]}]
        return []

    def stats(self, start: datetime, end: datetime, camera_ids: Optional[Iterable[str]] = None) -> Dict[str, Any]:
        evs = self.events(start, end, camera_ids=camera_ids, limit=100000)
        count = lambda k: sum(1 for e in evs if e["kind"] == k)  # noqa: E731
        return {
            "events": len(evs),
            "arrivals": count("arrived"),
            "departures": count("left"),
            "activities": sorted({e["subject"] for e in evs if e["kind"] == "activity_started"}),
            "pets_seen": sorted({e["subject"] for e in evs if e["kind"] == "pet_appeared"}),
            "objects_moved": sorted({e["subject"] for e in evs if e["kind"] == "object_moved"}),
            "rooms": sorted({e["room"] for e in evs}),
        }
