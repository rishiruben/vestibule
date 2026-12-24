"""The tools other agents can call. Transport-agnostic: `mcp_server.py` exposes these over MCP.

Every call: check the grant is active -> check it covers what's asked -> answer from a
`PolicyView` (never raw memory) -> write an audit entry. Denials say what is missing in a way
that doesn't reveal unshared data. For example, asking about an unshared room gets the same
reply as asking about a room with no camera.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

from .ask import Answer, ask, closest, exact, gather, home_tz, local_time, local_when, recap
from .asking import Unshared
from .llm import LLMConfig
from .memory import Memory, parse_iso
from .memory import utc_iso as _iso
from .models import follow
from .policy import NOT_SHARED, Grant, Policy, PolicyView

ROOM_ALIASES = {"lounge": "living room", "family room": "living room", "den": "living room",
                "study": "office", "front door": "porch", "doorstep": "porch"}


# Said with every "nobody", so it gives nothing away: a quiet shared room doesn't mean an empty home.
COVERS = "Only the rooms shared with you. Someone can be in a room you can't see."


class Denied(Exception):
    pass


class AgentAPI:
    def __init__(self, memory: Memory, policy: Policy, *, llm: Optional[LLMConfig] = None,
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc), tz=None,
                 boundaries=None, frames=None, pictures=None, detector=None, sources=None, plants=None, door=None):
        self.memory, self.policy, self.llm, self.clock = memory, policy, llm, clock
        # Redacted pictures (redact_image.py): all three are needed, and the resident turns it on per agent
        self.frames, self.pictures, self._detector = frames, pictures, detector
        self.sources = sources  # email, Drive and files (sources.py); every source is blocked until the resident picks a rule
        self.plants = plants    # the plant watcher (plants.py); read straight from the database if not given
        self.tz = tz or home_tz()
        if boundaries is None:
            from .boundaries import Boundaries
            boundaries = Boundaries(memory, self.tz)
        self.boundaries = boundaries
        if door is None:
            from .door import Door
            door = Door(memory, policy, pictures, clock)
        self.door = door        # where agents ask for more (door.py)

    def view(self, grant: Grant, now: datetime) -> PolicyView:
        """What this agent may see right now: its grant, then the house rules on top."""
        return PolicyView(self.memory, grant, now, self.boundaries.share_filter())

    # ---------------------------------------------------------------- plumbing

    def _log(self, *args: Any, **kw: Any) -> None:
        self.policy.log(*args, **kw)

    def _enter(self, grant: Optional[Grant], tool: str, args: Dict[str, Any], now: datetime):
        """The agent at the door: (its view, None), or (None, the refusal, already logged)."""
        why, say = "", ""
        follow(self.memory, self.llm)           # the resident may have chosen another model since
        if grant is None or not grant.active(now):
            why, say = "no active grant", "Access denied: this token is not valid (unknown, revoked or expired)."
        elif grant.paused_at:
            why, say = "this agent is paused", "The resident paused your access. Nothing is shared with you right now."
        elif self.policy.door(now)["closed"]:
            why, say = "the door is closed", "The resident isn't sharing anything right now."
        if why:
            self._log(grant.id if grant else "unknown", tool, args, "denied", why, now=now, reply={"error": say})
            return None, {"ok": False, "error": say}
        return self.view(grant, now), None

    def _refuse(self, v: PolicyView, tool: str, args: Dict[str, Any], d: "Denied", now: datetime) -> Dict[str, Any]:
        self._log(v.grant.id, tool, args, "denied", str(d), now=now, reply={"error": str(d)})
        return {"ok": False, "error": str(d)}

    def _answer(self, v: PolicyView, tool: str, args: Dict[str, Any], result: Dict[str, Any], now: datetime) -> Dict[str, Any]:
        """Log what the agent is about to be told, word for word, then hand it over."""
        returned = result.pop("_returned", 1)
        jpeg, receipt = result.pop("_jpeg", None), result.pop("_receipt", {})
        result.pop("_shape", None)                      # how the resident's app draws it: only for "see it as this agent"
        # The agent is never told something was withheld (that would reveal it); the resident sees it here.
        note = f"withheld by house rules: {v.filter.summary()}" if v.filter and v.filter.withheld else ""
        note = "; ".join(x for x in (note, result.pop("_note", "")) if x)
        self._log(v.grant.id, tool, args, "allowed", note, returned, now=now, reply={**result, **receipt},
                  held=v.filter.held if v.filter else [])
        return {"ok": True, **result, **({"_jpeg": jpeg} if jpeg else {})}

    def _run(self, grant: Optional[Grant], tool: str, args: Dict[str, Any], fn) -> Dict[str, Any]:
        now = self.clock()
        v, refused = self._enter(grant, tool, args, now)
        if v is None:
            return refused
        try:
            return self._answer(v, tool, args, fn(v, v.grant, now), now)
        except Denied as d:
            return self._refuse(v, tool, args, d, now)

    async def _arun(self, grant: Optional[Grant], tool: str, args: Dict[str, Any], fn) -> Dict[str, Any]:
        now = self.clock()
        v, refused = self._enter(grant, tool, args, now)
        if v is None:
            return refused
        try:
            return self._answer(v, tool, args, await fn(v, v.grant, now), now)
        except Denied as d:
            return self._refuse(v, tool, args, d, now)

    # One wording for each refusal. A room that's private, not shared or not there gets the very same words.

    @staticmethod
    def _not_shared(kind: str, what: str) -> Denied:
        return Denied(f"Not shared with you: {what}. You can ask the resident: request_access(kinds=['{kind}'], reason=...).")

    @staticmethod
    def _no_camera(room: str) -> Denied:
        return Denied(f"No shared camera covers '{room}'. You can ask the resident: request_access(rooms=['{room}'], reason=...).")

    def _need(self, grant: Grant, kind: str, what: str) -> None:
        if kind not in grant.kinds:
            raise self._not_shared(kind, what)

    @staticmethod
    def _need_detail(grant: Grant, level: str, what: str) -> None:
        order = ["aggregate", "summary", "full"]
        if order.index(grant.detail) < order.index(level):
            raise Denied(f"Not shared with you: {what} (needs '{level}' detail; your access is '{grant.detail}'). "
                         f"You can ask the resident: request_access(detail='{level}', reason=...).")

    def _rooms(self, view: PolicyView, room: Optional[str], kind: Optional[str] = None) -> Optional[List[str]]:
        """Camera ids for the room asked about (None = every shared one), limited to those that share `kind`."""
        cams = [c for c in view.cameras() if kind is None or view.grant.allows(c.id, kind)]
        if not room:
            return None if kind is None else [c.id for c in cams]
        r = str(room).lower().strip()[:60]
        r = ROOM_ALIASES.get(r, r)
        ids = [c.id for c in cams if c.room.lower() == r or c.name.lower() == r or (r and r in c.name.lower())]
        if not ids:
            raise self._no_camera(r)
        return ids

    def _as_of(self, ts: Optional[str], grant: Grant, now: datetime) -> Optional[str]:
        if not ts:
            return None
        if grant.detail == "aggregate":
            dt = parse_iso(ts).astimezone(self.tz).replace(minute=0, second=0)
            return dt.strftime("%-I %p").lower().replace(" ", "")
        return local_when(ts, self.tz, now)

    # ---------------------------------------------------------------- tools

    @property
    def detector(self):
        from .redact_image import Detector
        if self._detector is None or (type(self._detector) is Detector and not self._detector.available):
            self._detector = Detector()          # looked for again: the resident may just have downloaded it
        return self._detector

    def picture(self, grant: Optional[Grant], room: str) -> Dict[str, Any]:
        """The latest saved picture of a room, with people, faces and privacy masks blurred locally.

        Opt-in twice: the agent needs 'full' detail, and the resident must turn pictures on for that
        agent and camera. The JPEG is returned as `_jpeg` (the MCP layer sends it as an image)."""
        def fn(v: PolicyView, g: Grant, now):
            self._need_detail(g, "full", "pictures")
            if self.frames is None or self.pictures is None:
                raise Denied("Pictures aren't available from this home.")
            cams = self._rooms(v, room)
            # How far back a picture may be from: the access's own window, or that of a "yes" for a while.
            # "Live state only" still means the current view, so the last ten minutes.
            windows: Dict[str, Optional[float]] = {c: g.history_hours for c in self.pictures.cameras_for(g.id)}
            for x in g.extras:
                for c in x.pictures:
                    h = windows.get(c, 0)
                    windows[c] = None if h is None or x.history_hours is None else max(h, x.history_hours)
            cams = [c for c in (cams or []) if c in windows]
            if not cams:
                raise Denied(f"Not shared with you: pictures of '{str(room)[:60]}'. You can ask the resident: "
                             f"request_access(kinds=['pictures'], rooms=[...], reason=...).")
            from .redact_image import redact
            held = "No picture of this room can be shared right now."
            for cid in cams:
                h = windows[cid]
                earliest = None if h is None else now - timedelta(hours=max(h, 1 / 6))
                q = ("SELECT o.id, o.ts, o.scene FROM observations o JOIN frames f ON f.observation_id = o.id "
                     "WHERE o.camera_id = ?" + (" AND o.ts >= ?" if earliest else "") + " ORDER BY o.ts DESC LIMIT 1")
                args: List[Any] = [cid] + ([_iso(earliest)] if earliest else [])
                r = self.memory.db.execute(q, args).fetchone()
                if r is None:
                    continue
                reason = self._picture_blocked(v, cid, r)
                if reason:
                    return {"picture": None, "message": held, "_note": f"picture held back: {reason}", "_returned": 0}
                jpeg = self.frames.load(r["id"])
                if not jpeg:
                    continue
                try:
                    people = int(json.loads(r["scene"] or "{}").get("people", {}).get("count", 0))
                except (ValueError, AttributeError, TypeError):
                    people = 0
                red = redact(jpeg, self.detector, expected_people=people, masks=self.pictures.masks(cid))
                if not red.ok:
                    return {"picture": None, "message": held, "_note": f"picture held back: {red.reason}", "_returned": 0}
                cam = v.camera(cid)
                return {"picture": {"room": cam.room if cam else room, "camera": cam.name if cam else cid,
                                    "as_of": local_when(r["ts"], self.tz, now),
                                    "blurred": {"people": red.people_found, "faces": red.faces_found,
                                                "privacy_masks": red.masks}},
                        "_jpeg": red.jpeg, "_note": f"picture sent ({red.people_found} people blurred)",
                        "_receipt": {"_frame": r["id"]}}   # so the resident can look at the same picture later
            return {"picture": None, "message": "No recent picture of this room.", "_returned": 0}
        return self._run(grant, "picture", {"room": room}, fn)

    def search_documents(self, grant: Optional[Grant], query: str, source: Optional[str] = None,
                         limit: int = 5) -> Dict[str, Any]:
        """Email, Drive and local files this agent may see, searched in the text it would get."""
        def fn(v: PolicyView, g: Grant, now):
            self._need_detail(g, "summary", "documents")
            if self.sources is None:
                return {"documents": [], "_returned": 0}
            src = None
            if source:
                from .sources import SOURCES
                src = next((k for k, lab in SOURCES.items() if source.lower() in (k, lab.lower())), "none")
            hits, held = self.sources.search(g.id, query, src, limit, since=v.earliest())
            for h in hits:
                h["date"] = local_when(h.pop("ts"), self.tz, now)
            note = f"{held['held_back']} document(s) held back" if held["held_back"] else ""
            return {"documents": hits, "_returned": len(hits), "_note": note}
        return self._run(grant, "search_documents", {"query": query, "source": source}, fn)

    def read_document(self, grant: Optional[Grant], document_id: str) -> Dict[str, Any]:
        def fn(v: PolicyView, g: Grant, now):
            self._need_detail(g, "summary", "documents")
            doc, why = (self.sources.read(g.id, document_id, since=v.earliest()) if self.sources is not None
                        else (None, "no sources"))
            if doc is None:  # blocked, held back and missing all look the same to the agent
                return {"document": None, "message": "No such document.", "_returned": 0, "_note": why}
            doc["date"] = local_when(doc.pop("ts"), self.tz, now)
            return {"document": doc}
        return self._run(grant, "read_document", {"id": document_id}, fn)

    def _picture_blocked(self, v: PolicyView, cid: str, r) -> str:
        """Why the picture for this moment can't go out, or "" if it can. Pictures show everything, so any
        house rule that touches the camera or the moment holds it back."""
        f = v.filter
        if f is None:
            return ""
        ts = parse_iso(r["ts"])
        if not f.camera(cid, ts, count=False):
            return "a house rule covers this camera at that time"
        if f.hide_presence:
            return "a house rule hides whether anyone is home"
        if any(self.boundaries._allowlist_matches_camera(a, cid) for a in f._allowlists):
            return "this camera only shares listed facts"
        for e in self.memory.db.execute("SELECT text, tags FROM events WHERE observation_id = ?", (r["id"],)):
            if not f.text(e["text"], tags=json.loads(e["tags"] or "[]")):
                return "a house rule touched that moment"
        return ""

    def what_can_i_see(self, grant: Optional[Grant]) -> Dict[str, Any]:
        return self._run(grant, "what_can_i_see", {},
                         lambda v, g, now: {"access": g.describe(v.cameras())})

    @staticmethod
    def anyone_home(states) -> Optional[bool]:
        """Offline cameras say nothing about now: "unknown" (None), never a stale "nobody" or "1 person"."""
        states = [s for s in states if s["presence_shared"]]
        live = [s for s in states if s["online"]]
        return True if any(s["people"] for s in live) else (False if live and len(live) == len(states) else None)

    def who_is_home(self, grant: Optional[Grant], room: Optional[str] = None) -> Dict[str, Any]:
        def fn(v: PolicyView, g: Grant, now):
            self._need(g, "presence", "who is home")
            if v.presence_hidden:
                raise Denied("Not shared with you: whether anyone is home (a house rule).")
            states = [s for s in v.now(self._rooms(v, room, "presence")) if s["presence_shared"]]
            latest = max((s["updated"] for s in states if s["online"] and s["updated"]), default=None)
            anyone = self.anyone_home(states)
            covers = {} if anyone else {"covers": COVERS}
            if g.detail == "aggregate":
                if room:
                    raise Denied("Not shared with you: per-room presence (needs 'summary' detail; your access is 'aggregate').")
                return {"anyone_home": anyone, "as_of": self._as_of(latest, g, now), **covers}
            rooms = []
            for s in states:
                if s["online"]:
                    rooms.append({"room": s["room"], "camera": s["camera"], "people": s["people"],
                                  **({"activities": s["activities"]} if g.allows(s["camera_id"], "activities") else {}),
                                  "as_of": self._as_of(s["updated"], g, now)})
                else:
                    rooms.append({"room": s["room"], "camera": s["camera"], "camera_offline": True,
                                  "last_seen": self._as_of(s["updated"], g, now)})
            return {"anyone_home": anyone, "rooms": rooms, **covers, "_returned": len(rooms)}
        return self._run(grant, "who_is_home", {"room": room}, fn)

    def where_is(self, grant: Optional[Grant], item: str) -> Dict[str, Any]:
        def fn(v: PolicyView, g: Grant, now):
            from .routines import stitch_object_trail
            self._need(g, "objects", "object locations")
            self._need_detail(g, "summary", "object locations")
            hits = v.where_is(str(item)[:80])
            if not hits:
                return {"found": False, "answer": f"Not seen on any camera shared with you: {str(item)[:80]}.", "_returned": 0}
            out = [{"item": h["object"], "location": h["location"], "room": h["room"], "camera": h["camera"],
                    "visible_now": h["seen_now"], "since": self._as_of(h.get("since"), g, now)} for h in hits]
            trail = stitch_object_trail(v, item)[-5:] if g.history_hours != 0 else []
            return {"found": True, "results": out, **({"trail": trail} if trail else {}), "_returned": len(out)}
        return self._run(grant, "where_is", {"item": item}, fn)

    def routine_status(self, grant: Optional[Grant], days: int = 7) -> Dict[str, Any]:
        def fn(v: PolicyView, g: Grant, now):
            from .routines import routine_baseline
            self._need_detail(g, "summary", "routine baselines")
            res = routine_baseline(v, now=now, tz=self.tz, days=days)
            return {**res, "_returned": len(res["pet_routines"]) + len(res["anomalies"])}
        return self._run(grant, "routine_status", {"days": days}, fn)

    def recent_alerts(self, grant: Optional[Grant], hours: float = 24) -> Dict[str, Any]:
        def fn(v: PolicyView, g: Grant, now):
            from .watchers import Watchers
            self._need_detail(g, "summary", "alerts")
            hrs = max(0.0, min(float(hours), 24 * 7))
            ws = Watchers(self.memory, boundaries=self.boundaries)
            seen = {c.id for c in v.cameras()}
            out = []
            for a in ws.alerts(since=now - timedelta(hours=hrs), limit=200):
                facts = ws.gives_away(a)
                why = next((y for y in (v.why_not(f) if f["camera_id"] in seen else NOT_SHARED for f in facts) if y), "") if facts else NOT_SHARED
                if why:
                    v._held(why, alert=a["id"])
                    continue
                out.append({"time": local_when(a["ts"], self.tz, now), "room": a["room"],
                            "watcher": a["watcher_id"], "what": a["text"]})
            return {"alerts": out, "_returned": len(out)}
        return self._run(grant, "recent_alerts", {"hours": hours}, fn)

    def pets_status(self, grant: Optional[Grant]) -> Dict[str, Any]:
        def fn(v: PolicyView, g: Grant, now):
            self._need(g, "pets", "pets")
            states = v.now()
            if g.detail == "aggregate":
                return {"pets_in_view": sorted({k for s in states for k, _ in s["pets"]})}
            now_pets = [{"pet": k, "doing": a, "room": s["room"]} for s in states for k, a in s["pets"]]
            evs = v.events(now - timedelta(hours=12), now, kinds=["pet_appeared", "pet_left", "pet_activity"], limit=20)
            recent = [{"time": local_when(e["ts"], self.tz, now), "room": e["room"], "what": e["text"]} for e in evs]
            return {"now": now_pets, "last_12h": recent, "_returned": len(now_pets) + len(recent)}
        return self._run(grant, "pets_status", {}, fn)

    def plants_status(self, grant: Optional[Grant]) -> Dict[str, Any]:
        def fn(v: PolicyView, g: Grant, now):
            self._need(g, "plants", "plants")
            from .plants import EVENT_KINDS, PlantWatcher
            pw = self.plants if self.plants is not None else PlantWatcher(self.memory)

            def known(p, ts: Optional[str]) -> bool:   # past times only inside the access's history window
                lo = v.earliest(p.camera_id, "plants")
                return bool(ts) and lo != now and (lo is None or parse_iso(ts) >= lo)

            shown = []
            for p in pw.list():
                cam = v.camera(p.camera_id) if p.enabled and g.allows(p.camera_id, "plants") else None
                if cam is None:
                    continue
                f = v.filter
                if f is not None and not (f.camera(p.camera_id, now) and f.allows_fact(p.camera_id, "plants", p.name)
                                          and f.text(p.name, p.leaves(), p.soil)):
                    continue
                shown.append((p, cam, *p.water(now)))
            if g.detail == "aggregate":
                return {"plants": len(shown), "need_water": sum(1 for s in shown if s[2]),
                        "worse_than_usual": sum(1 for s in shown if s[0].health == "worse")}
            rows = [{"plant": p.name, "room": cam.room,
                     "leaves": p.leaves(), "soil": p.soil or "not judged yet",
                     "needs_water": needs,
                     "why": why if (known(p, p.last_watered) or not why.startswith("due")) else "watering is due",
                     "last_watered": self._as_of(p.last_watered, g, now) if known(p, p.last_watered) else None,
                     "last_checked": self._as_of(p.last_check, g, now) if known(p, p.last_check) else None}
                    for p, cam, needs, why in shown]
            evs = v.events(now - timedelta(days=7), None, kinds=list(EVENT_KINDS), limit=20, newest_first=True)
            recent = [{"time": local_when(e["ts"], self.tz, now), "room": e["room"], "what": e["text"]} for e in evs]
            return {"plants": rows, "last_7_days": recent, "_returned": len(rows) + len(recent)}
        return self._run(grant, "plants_status", {}, fn)

    def recent_events(self, grant: Optional[Grant], hours: float = 6, room: Optional[str] = None) -> Dict[str, Any]:
        def fn(v: PolicyView, g: Grant, now):
            self._need_detail(g, "summary", "event history")
            cams = self._rooms(v, room)
            hrs = max(0.0, min(float(hours), 24 * 7))
            evs = v.events(now - timedelta(hours=hrs), now, camera_ids=cams, limit=200)
            out = [{"time": local_when(e["ts"], self.tz, now), "room": e["room"], "what": e["text"]} for e in evs]
            note = None
            lo = v.earliest()
            if lo and lo > now - timedelta(hours=hrs):
                note = f"Your access covers only the {g.describe(v.cameras())['history']}."
            return {"events": out, **({"note": note} if note else {}), "_returned": len(out)}
        return self._run(grant, "recent_events", {"hours": hours, "room": room}, fn)

    def request_access(self, grant: Optional[Grant], kinds: Any = (), reason: str = "", rooms: Any = (),
                       hours: Optional[float] = None, detail: str = "", history_hours: Optional[float] = None) -> Dict[str, Any]:
        """Ask the resident for more. They answer in the app; `access_request` says how it went."""
        def fn(v: PolicyView, g: Grant, now):
            from .door import CannotAsk
            try:
                req = self.door.ask(g, v, kinds, reason=reason, rooms=rooms, hours=hours, detail=detail,
                                    history_hours=history_hours)
            except CannotAsk as e:
                raise Denied(str(e))
            return self._request(req, now)
        args = {"kinds": kinds, "rooms": rooms, "hours": hours, "detail": detail, "history_hours": history_hours, "reason": reason}
        return self._run(grant, "request_access", {k: v for k, v in args.items() if v not in (None, "", (), [])}, fn)

    def access_request(self, grant: Optional[Grant], request_id: int, quiet: bool = False) -> Dict[str, Any]:
        """How a request went: waiting, approved (and until when), denied or expired. `quiet` checks
        without a log line, for a call that is waiting for the answer."""
        now = self.clock()
        if quiet:
            req = self.door.get(int(request_id))
            return {"ok": True, **self._request(req, now)} if req and grant and req.grant_id == grant.id else {"ok": False}

        def fn(v: PolicyView, g: Grant, now):
            req = self.door.get(int(request_id))
            if req is None or req.grant_id != g.id:
                raise Denied("You have no request with that number.")
            return self._request(req, now)
        return self._run(grant, "access_request", {"request_id": request_id}, fn)

    def _request(self, req, now: datetime) -> Dict[str, Any]:
        say = {"open": "The resident has been asked. They haven't answered yet.",
               "approved": "The resident said yes" + (f", until {local_when(req.until, self.tz, now)}." if req.until else "."),
               "denied": "The resident said no. Don't ask for the same thing again today.",
               "expired": "Nobody answered within a day, so the request ended."}[req.status]
        return {"request": {"id": req.id, "asked_for": req.words(), "status": "waiting" if req.status == "open" else req.status},
                "message": say}

    async def ask_home(self, grant: Optional[Grant], question: str) -> Dict[str, Any]:
        question = str(question)[:500]

        async def fn(v: PolicyView, g: Grant, now):
            from .door import KIND_WORDS
            self._need_detail(g, "summary", "questions about the home")
            try:
                a = exact(question, v, now, self.tz)  # type: ignore[arg-type]
            except Unshared as u:
                if u.kind == "hidden":
                    raise Denied("Not shared with you: whether anyone is home (a house rule).")
                raise self._no_camera(u.room) if u.room else self._not_shared(u.kind, KIND_WORDS[u.kind])
            if a is None and g.detail == "full":
                a = await ask(question, v, llm=self.llm, now=now, tz=self.tz)  # type: ignore[arg-type]
            elif a is None:
                intent, label, facts, det = gather(question, v, now, self.tz)  # type: ignore[arg-type]
                head, lines = closest(facts, label, True) if facts and intent not in ("now", "where") else ("", [])
                a = Answer(det, "record", intent, label, facts, head=head, lines=lines)
            return {"answer": a.text, "phrased_by": a.model or a.source,
                    "sources": [f.text for f in a.facts if not a.citations or f.id in a.citations][:12],
                    **({"data": a.stats} if a.stats else {}), **({"warnings": a.warnings} if a.warnings else {}),
                    "_returned": len(a.facts), "_shape": {"strip": a.strip, "head": a.head, "lines": a.lines}}
        return await self._arun(grant, "ask_home", {"question": question}, fn)

    def workout_summary(self, grant: Optional[Grant], date: Optional[str] = None) -> Dict[str, Any]:
        """Workout sets on one day: exercise, reps, form problems and coaching. Text only."""
        def fn(v: PolicyView, g: Grant, now):
            import json as _json
            from .workouts import SCHEMA, plain_summary
            self._need(g, "workouts", "workouts")
            self._need_detail(g, "summary", "workouts")
            try:
                day = datetime.fromisoformat(date).date() if date else now.astimezone(self.tz).date()
            except ValueError:
                raise Denied("date must look like 2026-11-20")
            start = datetime.combine(day, datetime.min.time(), self.tz)
            if v.presence_hidden:  # a workout's time says someone was home; the house rules say agents can't know
                return {"sets": [], "_returned": 0}
            self.memory.db.executescript(SCHEMA)
            rows = self.memory.db.execute("SELECT * FROM workout_sets WHERE started >= ? AND started < ? ORDER BY started",
                                          (_iso(start), _iso(start + timedelta(days=1)))).fetchall()
            out = []
            for r in rows:
                ts = parse_iso(r["started"])
                cam = r["camera_id"]
                if not g.allows(cam or "*", "workouts"):   # a set filmed without a camera needs access to all of them
                    continue
                lo = v.earliest(cam or "*", "workouts")
                if lo is not None and ts < lo:
                    continue
                if self.boundaries._camera_blocked(cam or "", "share", ts):
                    continue
                if v.filter is not None and not v.filter.allows_kind(cam or "", "workouts"):
                    continue
                s = _json.loads(r["summary"])
                item = {"time": local_when(r["started"], self.tz, now), "exercise": s["label"], "reps": r["reps"],
                        "reps_without_form_problems": sum(1 for x in s["reps"] if not x["flags"]),
                        "form_problems": [{"what": i["say"], "reps": i["reps"]} for i in s["issues"]]}
                item["coaching"] = r["coach"] if g.detail == "full" and r["coach"] else plain_summary(s)
                out.append(item)
            return {"sets": out, "_returned": len(out)}
        return self._run(grant, "workout_summary", {"date": date}, fn)

    async def daily_recap(self, grant: Optional[Grant], date: Optional[str] = None) -> Dict[str, Any]:
        async def fn(v: PolicyView, g: Grant, now):
            self._need_detail(g, "summary", "the daily recap")
            day = None
            if date:
                try:
                    day = datetime.fromisoformat(date).replace(hour=12, tzinfo=self.tz)
                except ValueError:
                    raise Denied("date must look like 2026-11-20")
            r = await recap(v, day, llm=self.llm, now=now, tz=self.tz,  # type: ignore[arg-type]
                            phrase=g.detail == "full")
            return {"recap": r.text, "phrased_by": r.model or ("record" if r.source == "fallback" else r.source),
                    "totals": r.stats, **({"warnings": r.warnings} if r.warnings else {}),
                    "_returned": len(r.facts)}
        return await self._arun(grant, "daily_recap", {"date": date}, fn)
