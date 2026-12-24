"""Alerts for the resident: when something happens, and (telling.py) when it hasn't by a certain time, has gone
on for too long, or is unusual. They stay in the house; a webhook on the home network gets them within the house rules."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional

import httpx

from .boundaries import _subject_matches, in_window
from .changes import Change
from .memory import Memory, parse_iso, utc_iso
from .policy import EVENT_KIND
from .privacy import is_local_url
from .telling import KIND_OF, Tell, due, places, right_then, strange, told, usual_rooms

WATCHER_KINDS = ("item_appeared", "room_activity", "pet_event", "any_watch_item", "sensor_change", "plant_event", "told")

SCHEMA = """
CREATE TABLE IF NOT EXISTS watchers (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL,
  enabled INTEGER NOT NULL DEFAULT 1, params TEXT NOT NULL,
  cooldown_s REAL NOT NULL DEFAULT 300.0, webhook_url TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS alerts (
  id INTEGER PRIMARY KEY AUTOINCREMENT, watcher_id TEXT NOT NULL,
  ts TEXT NOT NULL, camera_id TEXT NOT NULL, room TEXT NOT NULL,
  kind TEXT NOT NULL, subject TEXT NOT NULL, text TEXT NOT NULL,
  tags TEXT NOT NULL DEFAULT '[]', delivered INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS alerts_ts ON alerts(ts);
"""


@dataclass
class Watcher:
    id: str
    name: str
    kind: str
    enabled: bool = True
    params: Dict[str, Any] = field(default_factory=dict)
    cooldown_s: float = 300.0
    webhook_url: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "kind": self.kind,
            "enabled": self.enabled,
            "params": self.params,
            "cooldown_s": self.cooldown_s,
            "webhook_url": self.webhook_url,
        }


class Watchers:
    """Manage local watcher rules and evaluate them against confirmed scene changes."""

    def __init__(self, memory: Memory, boundaries=None):
        self.memory = memory
        self.db = memory.db
        self.boundaries = boundaries
        self._looked: Dict[str, datetime] = {}
        self.db.executescript(SCHEMA)
        have = {r["name"] for r in self.db.execute("PRAGMA table_info(alerts)")}
        if "attempts" not in have:   # webhook sends: tries so far, and how it ended (sent, withheld, failed)
            self.db.execute("ALTER TABLE alerts ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0")
            self.db.execute("ALTER TABLE alerts ADD COLUMN outcome TEXT NOT NULL DEFAULT ''")
        if "home" not in have:       # it went off because nobody was home, or someone came home
            self.db.execute("ALTER TABLE alerts ADD COLUMN home INTEGER NOT NULL DEFAULT 0")
        self.db.commit()

    @staticmethod
    def validate(w: Watcher) -> None:
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,40}", w.id):
            raise ValueError("watcher id must be short lowercase letters, digits and dashes")
        if w.kind not in WATCHER_KINDS:
            raise ValueError(f"kind must be one of {WATCHER_KINDS}")
        if float(w.cooldown_s) < 0:
            raise ValueError("cooldown_s must be non-negative")
        start = w.params.get("start")
        end = w.params.get("end")
        if start or end:
            for k in (start, end):
                if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(k or "")):
                    raise ValueError("time window needs start and end like 22:00")
        if w.kind == "told":
            try:
                Tell.load(w.params).words()
            except (KeyError, TypeError, ValueError, AttributeError):
                raise ValueError("this alert isn't complete") from None
        if w.webhook_url and not is_local_url(w.webhook_url):
            raise ValueError("webhook URL must be a loopback/LAN address")

    def save(self, w: Watcher) -> Watcher:
        self.validate(w)
        self.db.execute(
            "INSERT INTO watchers(id, name, kind, enabled, params, cooldown_s, webhook_url, created_at) "
            "VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
            "name=excluded.name, kind=excluded.kind, enabled=excluded.enabled, params=excluded.params, "
            "cooldown_s=excluded.cooldown_s, webhook_url=excluded.webhook_url",
            (w.id, w.name.strip() or w.id, w.kind, int(w.enabled), json.dumps(w.params),
             float(w.cooldown_s), w.webhook_url.strip(), utc_iso(datetime.now(timezone.utc))),
        )
        self.db.commit()
        return self.get(w.id)  # type: ignore[return-value]

    @staticmethod
    def _row(r) -> Watcher:
        return Watcher(
            r["id"], r["name"], r["kind"], bool(r["enabled"]), json.loads(r["params"]),
            float(r["cooldown_s"]), r["webhook_url"],
        )

    def get(self, watcher_id: str) -> Optional[Watcher]:
        r = self.db.execute("SELECT * FROM watchers WHERE id=?", (watcher_id,)).fetchone()
        return self._row(r) if r else None

    def list(self, enabled_only: bool = False) -> List[Watcher]:
        rows = self.db.execute("SELECT * FROM watchers ORDER BY created_at, rowid").fetchall()
        out = [self._row(r) for r in rows]
        return [w for w in out if w.enabled] if enabled_only else out

    def delete(self, watcher_id: str) -> bool:
        cur = self.db.execute("DELETE FROM watchers WHERE id=?", (watcher_id,))
        self.db.commit()
        return cur.rowcount > 0

    def _matches_scope(self, w: Watcher, camera_id: str, room: str, ts: datetime) -> bool:
        cams = [str(x).strip() for x in (w.params.get("cameras") or []) if str(x).strip()]
        if cams and "*" not in cams and camera_id not in cams:
            return False
        rooms = [str(x).strip().lower() for x in (w.params.get("rooms") or []) if str(x).strip()]
        if rooms and room.lower() not in rooms:
            return False
        start, end, days = w.params.get("start"), w.params.get("end"), w.params.get("days")
        if start and end and not in_window(ts, str(start), str(end), self.tz):
            return False
        return not days or ts.astimezone(self.tz).weekday() in days

    @property
    def tz(self):
        return self.boundaries.tz if self.boundaries is not None else timezone.utc

    def _matches_change(self, w: Watcher, c: Change, household=None) -> bool:
        if w.kind == "told":
            return Tell.load(w.params).matches(c)
        if w.kind == "item_appeared":
            if c.kind not in ("object_appeared", "object_moved"):
                return False
            subs = [str(x).strip() for x in (w.params.get("subjects") or []) if str(x).strip()]
            return not subs or _subject_matches(c.subject, subs)
        if w.kind == "room_activity":
            if c.kind not in ("arrived", "activity_started"):
                return False
            acts = [str(x).strip().lower() for x in (w.params.get("activities") or []) if str(x).strip()]
            return not acts or c.subject.lower() in acts or _subject_matches(c.subject, acts)
        if w.kind == "pet_event":
            if c.kind not in ("pet_appeared", "pet_activity"):
                return False
            pets = [str(x).strip().lower() for x in (w.params.get("pets") or []) if str(x).strip()]
            return not pets or _subject_matches(c.subject, pets)
        if w.kind == "sensor_change":  # a Home Assistant entity changed; optional subjects = its labels
            if c.kind != "sensor_changed":
                return False
            subs = [str(x).strip() for x in (w.params.get("subjects") or []) if str(x).strip()]
            states = [str(x).strip().lower() for x in (w.params.get("states") or []) if str(x).strip()]
            return (not subs or _subject_matches(c.subject, subs)) and (not states or c.detail.lower() in states)
        if w.kind == "plant_event":  # a plant needs water or looks unwell; optional subjects = plant names
            events = [str(x).strip().lower() for x in (w.params.get("events") or ("needs_water", "unwell")) if str(x).strip()]
            if not c.kind.startswith("plant_") or c.kind[len("plant_"):] not in events:
                return False
            subs = [str(x).strip() for x in (w.params.get("subjects") or []) if str(x).strip()]
            return not subs or _subject_matches(c.subject, subs)
        if w.kind == "any_watch_item":
            if c.kind not in ("object_appeared", "object_moved") or household is None:
                return False
            watch = [str(x).strip() for x in (household.profile().get("watch") or []) if str(x).strip()]
            return bool(watch) and _subject_matches(c.subject, watch)
        return False

    def _in_cooldown(self, watcher_id: str, camera_id: str, ts: datetime, cooldown_s: float) -> bool:
        if cooldown_s <= 0:
            return False
        r = self.db.execute(
            "SELECT ts FROM alerts WHERE watcher_id=? AND camera_id=? ORDER BY id DESC LIMIT 1",
            (watcher_id, camera_id),
        ).fetchone()
        if r is None:
            return False
        return (ts - parse_iso(r["ts"])) < timedelta(seconds=cooldown_s)

    def evaluate(self, camera_id: str, changes: List[Change], ts: datetime, *,
                 tags: Iterable[str] = (), change_tags: Optional[List[List[str]]] = None,
                 household=None) -> List[Dict[str, Any]]:
        if not changes:
            return []
        if self.boundaries is not None and self.boundaries.recording_blocked(camera_id, ts):
            return []
        cam = self.memory.camera(camera_id)
        room = cam.room if cam else "unknown"
        cam_name = cam.name if cam else camera_id
        emitted: List[Dict[str, Any]] = []

        for w in self.list(enabled_only=True):
            if not self._matches_scope(w, camera_id, room, ts):
                continue
            if self._in_cooldown(w.id, camera_id, ts, w.cooldown_s):
                continue
            for idx, c in enumerate(changes):
                t = Tell.load(w.params) if w.kind == "told" else None
                if not self._matches_change(w, c, household=household) or (t is not None and not right_then(t, self.memory, ts, self.tz)):
                    continue
                ctags = change_tags[idx] if change_tags and idx < len(change_tags) else []
                merged, home = sorted(set(tags) | set(ctags)), int(t is not None and (t.away or t.back))
                if self.boundaries is not None and self.boundaries.record_blocked_by_tags(merged):
                    continue
                text = told(c, room, {}) if t is not None else f"{w.name}: {told(c, room, {})}"
                cur = self.db.execute(
                    "INSERT INTO alerts(watcher_id, ts, camera_id, room, kind, subject, text, tags, home) "
                    "VALUES (?,?,?,?,?,?,?,?,?)",
                    (w.id, utc_iso(ts), camera_id, room, c.kind, c.subject, text, json.dumps(merged), home),
                )
                emitted.append({
                    "id": cur.lastrowid, "watcher_id": w.id, "ts": utc_iso(ts),
                    "camera_id": camera_id, "camera": cam_name, "room": room,
                    "kind": c.kind, "subject": c.subject, "text": text,
                    "tags": merged, "delivered": False, "home": home,
                })
                break  # one alert per watcher per evaluation (cooldown starts)

        if emitted:
            self.db.commit()
        return emitted

    def check(self, now: datetime) -> int:
        """The alerts that go by the clock: something hasn't happened by a time, has gone on for too long, or is
        unusual. Each is told once. Runs every half minute or so; returns how many went off."""
        n = 0
        for w in self.list(enabled_only=True):
            t = Tell.load(w.params) if w.kind == "told" else None
            if t is None or (t.shape == "happens" and not t.away):
                continue
            since = parse_iso(w.params["since"]) if w.params.get("since") else None
            if t.shape == "unusual":
                if now - self._looked.get(w.id, now - timedelta(days=1)) < timedelta(minutes=10):
                    continue
                self._looked[w.id] = now
                found = [(u.text + ".", o, u.pet) for u, o in strange(t, self.memory, now, self.tz) if since is None or o.start >= since]
            else:
                found = [((o.words or t.went_off()) + "." + self._dark(t, now), o, "") for o in due(t, self.memory, now, self.tz, since)]
            for text, o, pet in found:
                rows = self.db.execute(f"SELECT kind, subject, camera_id, tags FROM events WHERE id IN ({','.join('?' * len(o.events))})", o.events).fetchall() if o.events else []
                if t.shape not in ("unusual", "happens"):
                    kind, subject, (cam, room) = KIND_OF[t.about], t.subject or "people", places(t, self.memory, o)
                elif rows:
                    kind, subject, cam, room = rows[0]["kind"], rows[0]["subject"], rows[0]["camera_id"], o.room
                else:                              # something that didn't happen: that's about every room
                    kind, subject, cam, room = "pet_activity" if pet else "left", pet or "people", "*", ""
                if self.db.execute("SELECT 1 FROM alerts WHERE watcher_id=? AND subject=? AND ABS(STRFTIME('%s', ts) - STRFTIME('%s', ?)) <= ?",
                                   (w.id, subject, utc_iso(o.start), 0 if t.shape == "unusual" else w.cooldown_s)).fetchone():
                    continue                       # told already
                tags = sorted({x for r in rows for x in json.loads(r["tags"] or "[]")})
                self.db.execute("INSERT INTO alerts(watcher_id, ts, camera_id, room, kind, subject, text, tags, home) VALUES (?,?,?,?,?,?,?,?,?)",
                                (w.id, utc_iso(o.start), cam, room, kind, subject, text, json.dumps(tags), int(t.away)))
                n += 1
        if n:
            self.db.commit()
        return n

    def _dark(self, t: Tell, now: datetime) -> str:
        """A camera that's off can't have seen it: say so, rather than sound sure."""
        off = sorted({s["room"] for s in self.memory.now(None, now) if not s["online"]})
        mine = usual_rooms(t, self.memory, now, self.tz) if off else []
        off = [r for r in off if r.lower() in mine]
        if not off:
            return ""
        which = f"The {off[0]} camera is" if len(off) == 1 else f"{len(off)} cameras are"
        return f" {which} off or offline, so {'it may have been missed' if t.absent or t.shape == 'not_by' else 'that may have changed'}."

    def alerts(self, since: Optional[datetime] = None, limit: int = 50) -> List[Dict[str, Any]]:
        q, args = "SELECT * FROM alerts", []
        if since is not None:
            q += " WHERE ts >= ?"
            args.append(utc_iso(since))
        q += " ORDER BY ts DESC, id DESC LIMIT ?"
        args.append(limit)
        out = []
        for r in self.db.execute(q, args):
            d = dict(r)
            d["tags"] = json.loads(d["tags"] or "[]")
            d["delivered"] = bool(d["delivered"])
            out.append(d)
        return out

    def pending(self, now: datetime, max_age: timedelta = timedelta(hours=1), tries: int = 5) -> List[Dict[str, Any]]:
        """Alerts still waiting to go to a webhook: recent, not sent, not withheld, not given up on."""
        rows = self.db.execute(
            "SELECT a.* FROM alerts a JOIN watchers w ON w.id = a.watcher_id WHERE w.webhook_url != '' AND a.delivered = 0 "
            "AND a.outcome = '' AND a.attempts < ? AND a.ts >= ? ORDER BY a.id LIMIT 50", (tries, utc_iso(now - max_age)))
        return [dict(r) | {"tags": json.loads(r["tags"] or "[]")} for r in rows]

    async def deliver_pending(self, *, client: Optional[httpx.AsyncClient] = None, now: Optional[datetime] = None) -> int:
        """Send whatever is waiting, however the alert came about (a described frame, a quiet one, a
        close-up, a sound, a plant check or Home Assistant). A webhook that doesn't answer is tried again."""
        return await self.deliver_webhooks(self.pending(now or datetime.now(timezone.utc)), client=client)

    async def deliver_webhooks(self, alerts_list: List[Dict[str, Any]], *,
                               client: Optional[httpx.AsyncClient] = None) -> int:
        if not alerts_list:
            return 0
        sf = self.boundaries.share_filter() if self.boundaries is not None else None
        own = client is None
        http = client or httpx.AsyncClient(timeout=5.0, follow_redirects=False)
        sent = 0
        try:
            for a in alerts_list:
                w = self.get(a["watcher_id"])
                if w is None or not w.webhook_url or not is_local_url(w.webhook_url):
                    continue
                if sf is not None and not self._shareable(sf, a):
                    self.db.execute("UPDATE alerts SET outcome='withheld' WHERE id=?", (a["id"],))
                    continue
                payload = {k: a[k] for k in ("id", "watcher_id", "ts", "camera_id", "room", "kind", "subject", "text")}
                try:
                    r = await http.post(w.webhook_url, json=payload)
                    ok = 200 <= r.status_code < 300
                except Exception:  # noqa: BLE001
                    ok = False
                if ok:
                    sent += 1
                    self.db.execute("UPDATE alerts SET delivered=1, outcome='sent', attempts=attempts+1 WHERE id=?", (a["id"],))
                else:
                    self.db.execute("UPDATE alerts SET attempts=attempts+1, "
                                    "outcome=CASE WHEN attempts+1 >= 5 THEN 'failed' ELSE '' END WHERE id=?", (a["id"],))
            self.db.commit()
        finally:
            if own:
                await http.aclose()
        return sent

    def gives_away(self, a: Dict[str, Any]) -> List[Dict[str, Any]]:
        """The facts an alert tells. Each has to be allowed before anyone outside hears it, whether that's an agent or
        a webhook. "Nobody has been in view for 5 hours" is about every room. So is "a dog barked" from an alert for
        when nobody is home: whoever hears it knows that nobody is. Empty means there's no telling: then nobody does."""
        every = [c.id for c in self.memory.cameras()]
        out = [{**a, "camera_id": c} for c in (every if a["camera_id"] == "*" else [a["camera_id"]])]
        return out + [{**a, "camera_id": c, "kind": "left", "subject": "people"} for c in every] if out and a["home"] else out

    def _shareable(self, sf, a: Dict[str, Any]) -> bool:
        """A webhook is the outside of the house: the same house rules as for agents."""
        ts, facts = parse_iso(a["ts"]), [(f["camera_id"], EVENT_KIND.get(f["kind"], "objects"), f["subject"]) for f in self.gives_away(a)]
        return bool(facts) and sf.text(a["text"], a["subject"], tags=a.get("tags") or []) \
            and not (sf.hide_presence and any(k in ("presence", "activities") for _, k, _ in facts)) \
            and all(sf.camera(c, ts, count=False) and sf.allows_fact(c, k, who, count=False) for c, k, who in facts)
