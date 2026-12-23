"""The door: an agent asks for something it can't see, and the resident says yes or no.

Without this, an agent that needs more simply fails, and the resident finds out by reading a log.
With it, the agent says what it wants and why ("the pets in the living room for an hour, to tell you
if the dog was fed"), and the resident answers in the app: for an hour, for today, always, or no.

- A yes for a while becomes an *extra* on the agent's grant (policy.py) that ends by itself. A yes for
  good changes the grant.
- House rules still win. If one covers what was asked for, the resident is told so; the agent isn't.
- An agent learns nothing from asking: a room without a camera, a private room and a room that just
  isn't shared all get the same reply.
- It can't nag: three requests can wait at once, the same one isn't asked twice, and after a no the
  same thing can't be asked for again for six hours.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional

import httpx

from .memory import Memory, parse_iso, utc_iso
from .policy import DETAILS, KINDS, Access, Grant, Policy, PolicyView
from .privacy import is_local_url

ASKABLE = KINDS + ("pictures",)
KIND_WORDS = {"presence": "who is home", "activities": "what people are doing", "pets": "the pets",
              "objects": "where things are", "food": "meals", "workouts": "workouts", "audio": "sounds",
              "sensors": "Home Assistant sensors", "plants": "the plants", "pictures": "blurred pictures"}
MAX_OPEN = 3
EXPIRES = timedelta(hours=24)
AFTER_NO = timedelta(hours=6)

SCHEMA = """
CREATE TABLE IF NOT EXISTS access_requests (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL,
  grant_id TEXT NOT NULL REFERENCES grants(id) ON DELETE CASCADE,
  kinds TEXT NOT NULL, rooms TEXT NOT NULL, hours REAL, detail TEXT NOT NULL DEFAULT '', history_hours REAL,
  reason TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'open',
  decided TEXT, until TEXT, given TEXT, notified INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS access_requests_status ON access_requests(status);
"""


class CannotAsk(ValueError):
    """Why this request wasn't passed on, in words for the agent."""


@dataclass
class Request:
    id: int
    ts: str
    grant_id: str
    kinds: List[str]
    rooms: List[str]
    hours: Optional[float]
    detail: str
    history_hours: Optional[float]
    reason: str
    status: str                       # open, approved, denied, expired
    decided: Optional[str] = None
    until: Optional[str] = None       # approved for a while: when it ends
    given: Dict[str, Any] = field(default_factory=dict)

    def words(self) -> str:
        """'the pets and sounds in the living room, for 1 hour'."""
        what = join_words([KIND_WORDS[k] for k in self.kinds]) or "more detail"
        where = f" in the {join_words(self.rooms)}" if self.rooms else ""
        back = "" if self.history_hours is None else f", going back {self.history_hours:g} hours"
        return what + where + back + (f", for {span_words(self.hours)}" if self.hours else "")


def join_words(xs: Iterable[str]) -> str:
    xs = [x for x in xs if x]
    return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + (" and " + xs[-1] if xs else "")


def span_words(hours: float) -> str:
    if hours < 1:
        return f"{round(hours * 60)} minutes"
    if hours >= 48:
        return f"{round(hours / 24)} days"
    return f"{hours:g} hour{'' if hours == 1 else 's'}"


class Door:
    def __init__(self, memory: Memory, policy: Policy, pictures=None,
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.memory, self.db, self.policy, self.pictures, self.clock = memory, memory.db, policy, pictures, clock
        self.db.executescript(SCHEMA)
        self.db.commit()

    # ---------------------------------------------------------------- the agent's side

    def ask(self, grant: Grant, view: PolicyView, kinds: Iterable[str] = (), *, reason: str = "",
            rooms: Iterable[str] = (), hours: Optional[float] = None, detail: str = "",
            history_hours: Optional[float] = None) -> Request:
        """Pass a request to the resident. Raises CannotAsk with something the agent can act on."""
        now = self.clock()
        kinds = [str(k).strip().lower() for k in ([kinds] if isinstance(kinds, str) else kinds or [])]
        kinds = [k for k in ASKABLE if k in {"objects" if k == "items" else k for k in kinds}] if all(
            k in ASKABLE or k == "items" for k in kinds) else self._bad_kinds(kinds)
        rooms = sorted({re.sub(r"\s+", " ", str(r)).strip().lower()[:40] for r in
                        ([rooms] if isinstance(rooms, str) else rooms or []) if str(r).strip()})[:8]
        if detail and detail not in DETAILS:
            raise CannotAsk(f"detail must be one of {', '.join(DETAILS)}")
        if not kinds and not detail and history_hours is None and not rooms:
            raise CannotAsk(f"say what you'd like to see: kinds can be {', '.join(ASKABLE)}")
        if not kinds and rooms:
            kinds = [k for k in KINDS if k in grant.kinds] or ["presence"]
        hours = None if hours is None else min(max(float(hours), 0.25), 24 * 30)
        history_hours = None if history_hours is None else min(max(float(history_hours), 0.0), 24 * 365)
        reason = re.sub(r"\s+", " ", str(reason or "")).strip()[:280]
        if self._has(view, kinds, rooms, detail, history_hours):
            raise CannotAsk("You already have this. Call what_can_i_see to check your access.")
        self.expire(now)
        key = (json.dumps(kinds), json.dumps(rooms), detail)
        mine = [self._row(r) for r in self.db.execute(
            "SELECT * FROM access_requests WHERE grant_id=? ORDER BY id DESC LIMIT 50", (grant.id,))]
        for r in mine:
            same = (json.dumps(r.kinds), json.dumps(r.rooms), r.detail) == key
            if same and r.status == "open":
                return r
            if same and r.status == "denied" and parse_iso(r.decided or r.ts) > now - AFTER_NO:
                raise CannotAsk("The resident already said no to this. Don't ask again today.")
        if sum(1 for r in mine if r.status == "open") >= MAX_OPEN:
            raise CannotAsk(f"{MAX_OPEN} of your requests are still waiting. Wait for an answer before asking for more.")
        cur = self.db.execute(
            "INSERT INTO access_requests(ts, grant_id, kinds, rooms, hours, detail, history_hours, reason) "
            "VALUES (?,?,?,?,?,?,?,?)", (utc_iso(now), grant.id, *key[:2], hours, detail, history_hours, reason))
        self.db.commit()
        return self.get(int(cur.lastrowid))  # type: ignore[return-value]

    @staticmethod
    def _bad_kinds(kinds: List[str]) -> List[str]:
        bad = [k for k in kinds if k not in ASKABLE and k != "items"]
        raise CannotAsk(f"unknown kind: {', '.join(bad)[:80]}. Kinds are {', '.join(ASKABLE)}.")

    def _has(self, view: PolicyView, kinds: List[str], rooms: List[str], detail: str, history: Optional[float]) -> bool:
        """Whether the agent can already see all of it. Judged on what it can really see, so a room
        hidden by a house rule isn't given away by "you already have this"."""
        g = view.grant
        if detail and DETAILS.index(detail) > DETAILS.index(g.detail):
            return False
        if history is not None and g.history_hours is not None and history > g.history_hours:
            return False
        cams = view.cameras()
        targets = [[c.id for c in cams if c.room.lower() == r or c.name.lower() == r] for r in rooms] or [[c.id for c in cams]]
        pics = set(self.pictures.cameras_for(g.id)) if self.pictures is not None else set()
        pics |= {c for x in g.extras for c in x.pictures}
        return all(ids and all((c in pics) if k == "pictures" else g.allows(c, k) for c in ids for k in kinds) for ids in targets)

    # ---------------------------------------------------------------- the resident's side

    @staticmethod
    def _row(r) -> Request:
        return Request(r["id"], r["ts"], r["grant_id"], json.loads(r["kinds"]), json.loads(r["rooms"]), r["hours"],
                       r["detail"], r["history_hours"], r["reason"], r["status"], r["decided"], r["until"],
                       json.loads(r["given"]) if r["given"] else {})

    def get(self, rid: int) -> Optional[Request]:
        r = self.db.execute("SELECT * FROM access_requests WHERE id=?", (rid,)).fetchone()
        return self._row(r) if r else None

    def waiting(self) -> List[Request]:
        self.expire(self.clock())
        return [self._row(r) for r in self.db.execute(
            "SELECT q.* FROM access_requests q JOIN grants g ON g.id=q.grant_id AND g.revoked_at IS NULL "
            "WHERE q.status='open' ORDER BY q.id")]

    def answered(self, limit: int = 20) -> List[Request]:
        return [self._row(r) for r in self.db.execute(
            "SELECT * FROM access_requests WHERE status IN ('approved', 'denied') ORDER BY decided DESC, id DESC LIMIT ?", (limit,))]

    def expire(self, now: datetime) -> None:
        cur = self.db.execute("UPDATE access_requests SET status='expired' WHERE status='open' AND ts < ?",
                              (utc_iso(now - EXPIRES),))
        if cur.rowcount:
            self.db.commit()

    def cameras_for(self, req: Request) -> List[str]:
        """The cameras a request is about. With no room named, the ones the agent has now ("*" stays "*")."""
        if req.rooms:
            return [c.id for c in self.memory.cameras() if c.room.lower() in req.rooms or c.name.lower() in req.rooms]
        g = self.policy.grant(req.grant_id)
        return [c for c, k in (g.access or {}).items() if k] if g and any((g.access or {}).values()) else ["*"]

    def approve(self, rid: int, *, until: Optional[datetime] = None, kinds: Optional[Iterable[str]] = None,
                cameras: Optional[Iterable[str]] = None) -> Request:
        """Yes: until a moment in time, or for good (until=None). The resident can give less than was asked."""
        now = self.clock()
        req = self._open(rid)
        grant = self.policy.grant(req.grant_id)
        if grant is None or not grant.active(now):
            raise ValueError("that agent's access has ended")
        ks = [k for k in (req.kinds if kinds is None else kinds)]
        if set(ks) - set(ASKABLE):
            raise ValueError(f"unknown kinds: {sorted(set(ks) - set(ASKABLE))}")
        cams = list(self.cameras_for(req) if cameras is None else cameras)
        if (ks and not cams) or (not ks and not req.detail and req.history_hours is None):
            raise ValueError("no camera covers that room, so there's nothing to share yet")
        facts = {k for k in ks if k != "pictures"}
        table: Access = {c: set(facts) for c in cams} if facts else {}
        pics = [] if "pictures" not in ks else (
            [c.id for c in self.memory.cameras()] if "*" in cams else [c for c in cams])
        detail = "full" if pics else req.detail or ("summary" if grant.detail == "aggregate" and req.rooms else "")
        if until is None:
            merged = {c: set(k) for c, k in (grant.access or {}).items()}
            for c, k in table.items():
                merged[c] = set(merged.get(c, merged.get("*", set()))) | k
                if c == "*":
                    for other in merged:
                        merged[other] |= k
            change: Dict[str, Any] = {"access": merged}
            if detail and DETAILS.index(detail) > DETAILS.index(grant.detail):
                change["detail"] = detail
            if req.history_hours is not None and grant.history_hours is not None:
                change["history_hours"] = max(grant.history_hours, req.history_hours)
            self.policy.update_grant(grant.id, **change)
            if pics and self.pictures is not None:
                self.pictures.set_cameras(grant.id, set(self.pictures.cameras_for(grant.id)) | set(pics))
        else:
            back = req.history_hours if req.history_hours is not None else grant.history_hours
            if req.history_hours is not None and not table:   # more history, for what it already sees
                table = {c: set(k) for c, k in (grant.access or {}).items()}
            self.policy.add_extra(grant.id, table, until, detail=detail, history_hours=back, pictures=pics,
                                  request_id=rid, now=now)
        self.db.execute("UPDATE access_requests SET status='approved', decided=?, until=?, given=? WHERE id=?",
                        (utc_iso(now), utc_iso(until) if until else None, json.dumps({"kinds": ks, "cameras": cams}), rid))
        self.db.commit()
        return self.get(rid)  # type: ignore[return-value]

    def deny(self, rid: int) -> Request:
        self._open(rid)
        self.db.execute("UPDATE access_requests SET status='denied', decided=? WHERE id=?", (utc_iso(self.clock()), rid))
        self.db.commit()
        return self.get(rid)  # type: ignore[return-value]

    def _open(self, rid: int) -> Request:
        req = self.get(rid)
        if req is None or req.status != "open":
            raise ValueError("that request was already answered or has expired")
        return req

    # ---------------------------------------------------------------- telling the resident

    def notify_url(self) -> str:
        return str(self.memory.get_meta("notify_url") or "")

    def set_notify_url(self, url: str) -> str:
        url = str(url or "").strip()
        if url and not is_local_url(url):
            raise ValueError("the address must be on this computer or your home network")
        self.memory.set_meta("notify_url", url or None)
        return url

    async def deliver(self, client: Optional[httpx.AsyncClient] = None, app_url: str = "") -> int:
        """Post new requests to the resident's own address (Home Assistant, ntfy...), once each."""
        url = self.notify_url()
        rows = [r for r in self.waiting() if not self.db.execute(
            "SELECT notified FROM access_requests WHERE id=?", (r.id,)).fetchone()["notified"]]
        if not url or not rows:
            return 0
        http, sent = client or httpx.AsyncClient(timeout=5.0, follow_redirects=False), 0
        try:
            for r in rows:
                g = self.policy.grant(r.grant_id)
                body = {"type": "access_request", "id": r.id, "agent": g.name if g else r.grant_id, "wants": r.words(),
                        "reason": r.reason, "text": f"{g.name if g else r.grant_id} asks to see {r.words()}",
                        **({"url": app_url} if app_url else {})}
                try:
                    ok = 200 <= (await http.post(url, json=body)).status_code < 300
                except Exception:  # noqa: BLE001 - tried again on the next round
                    ok = False
                if ok:
                    self.db.execute("UPDATE access_requests SET notified=1 WHERE id=?", (r.id,))
                    sent += 1
            self.db.commit()
        finally:
            if client is None:
                await http.aclose()
        return sent
