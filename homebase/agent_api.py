"""The tools other agents can call. Transport-agnostic: `mcp_server.py` exposes these over MCP.

Every call: check the grant is active -> check it covers what's asked -> answer from a
`PolicyView` (never raw memory) -> write an audit entry. Denials say what is missing in a way
that doesn't reveal unshared data. For example, asking about an unshared room gets the same
reply as asking about a room with no camera.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

from .ask import ask, gather, home_tz, local_time, local_when, recap
from .ask import Answer
from .llm import LLMConfig
from .memory import Memory, parse_iso
from .policy import Grant, Policy, PolicyView

ROOM_ALIASES = {"lounge": "living room", "family room": "living room", "den": "living room",
                "study": "office", "front door": "porch", "doorstep": "porch"}


class Denied(Exception):
    pass


class AgentAPI:
    def __init__(self, memory: Memory, policy: Policy, *, llm: Optional[LLMConfig] = None,
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc), tz=None):
        self.memory, self.policy, self.llm, self.clock = memory, policy, llm, clock
        self.tz = tz or home_tz()

    # ---------------------------------------------------------------- plumbing

    def _run(self, grant: Optional[Grant], tool: str, args: Dict[str, Any], fn) -> Dict[str, Any]:
        now = self.clock()
        agent = grant.id if grant else "unknown"
        if grant is None or not grant.active(now):
            self.policy.log(agent, tool, args, "denied", "no active grant", now=now)
            return {"ok": False, "error": "Access denied: this token is not valid (unknown, revoked or expired)."}
        try:
            result = fn(PolicyView(self.memory, grant, now), grant, now)
        except Denied as d:
            self.policy.log(agent, tool, args, "denied", str(d), now=now)
            return {"ok": False, "error": str(d)}
        returned = result.pop("_returned", 1)
        self.policy.log(agent, tool, args, "allowed", "", returned, now=now)
        return {"ok": True, **result}

    async def _arun(self, grant, tool, args, fn) -> Dict[str, Any]:
        now = self.clock()
        agent = grant.id if grant else "unknown"
        if grant is None or not grant.active(now):
            self.policy.log(agent, tool, args, "denied", "no active grant", now=now)
            return {"ok": False, "error": "Access denied: this token is not valid (unknown, revoked or expired)."}
        try:
            result = await fn(PolicyView(self.memory, grant, now), grant, now)
        except Denied as d:
            self.policy.log(agent, tool, args, "denied", str(d), now=now)
            return {"ok": False, "error": str(d)}
        returned = result.pop("_returned", 1)
        self.policy.log(agent, tool, args, "allowed", "", returned, now=now)
        return {"ok": True, **result}

    @staticmethod
    def _need(grant: Grant, kind: str, what: str) -> None:
        if kind not in grant.kinds:
            raise Denied(f"Not shared with you: {what}. Ask the resident to add '{kind}' to your access.")

    @staticmethod
    def _need_detail(grant: Grant, level: str, what: str) -> None:
        order = ["aggregate", "summary", "full"]
        if order.index(grant.detail) < order.index(level):
            raise Denied(f"Not shared with you: {what} (needs '{level}' detail; your access is '{grant.detail}').")

    def _rooms(self, view: PolicyView, room: Optional[str]) -> Optional[List[str]]:
        if not room:
            return None
        r = room.lower().strip()
        r = ROOM_ALIASES.get(r, r)
        ids = [c.id for c in view.cameras() if c.room == r or c.name.lower() == r or r in c.name.lower()]
        if not ids:
            # Same answer whether the room has no camera or just isn't shared: no leak.
            raise Denied(f"No shared camera covers '{room}'.")
        return ids

    def _as_of(self, ts: Optional[str], grant: Grant, now: datetime) -> Optional[str]:
        if not ts:
            return None
        if grant.detail == "aggregate":
            dt = parse_iso(ts).astimezone(self.tz).replace(minute=0, second=0)
            return dt.strftime("%-I %p").lower().replace(" ", "")
        return local_when(ts, self.tz, now)

    # ---------------------------------------------------------------- tools

    def what_can_i_see(self, grant: Optional[Grant]) -> Dict[str, Any]:
        return self._run(grant, "what_can_i_see", {},
                         lambda v, g, now: {"access": g.describe(self.memory.cameras())})

    def who_is_home(self, grant: Optional[Grant], room: Optional[str] = None) -> Dict[str, Any]:
        def fn(v: PolicyView, g: Grant, now):
            self._need(g, "presence", "who is home")
            cams = self._rooms(v, room)
            states = v.now(cams)
            latest = max((s["updated"] for s in states if s["updated"]), default=None)
            if g.detail == "aggregate":
                if room:
                    raise Denied("Not shared with you: per-room presence (needs 'summary' detail; your access is 'aggregate').")
                return {"anyone_home": any(s["people"] for s in states), "as_of": self._as_of(latest, g, now)}
            rooms = [{"room": s["room"], "camera": s["camera"], "people": s["people"],
                      **({"activities": s["activities"]} if "activities" in g.kinds else {}),
                      "as_of": self._as_of(s["updated"], g, now)} for s in states]
            return {"anyone_home": any(s["people"] for s in states), "rooms": rooms, "_returned": len(rooms)}
        return self._run(grant, "who_is_home", {"room": room}, fn)

    def where_is(self, grant: Optional[Grant], item: str) -> Dict[str, Any]:
        def fn(v: PolicyView, g: Grant, now):
            self._need(g, "objects", "object locations")
            self._need_detail(g, "summary", "object locations")
            hits = v.where_is(item)
            if not hits:
                return {"found": False, "answer": f"Not seen on any camera shared with you: {item}.", "_returned": 0}
            out = [{"item": h["object"], "location": h["location"], "room": h["room"], "camera": h["camera"],
                    "visible_now": h["seen_now"], "since": self._as_of(h.get("since"), g, now)} for h in hits]
            return {"found": True, "results": out, "_returned": len(out)}
        return self._run(grant, "where_is", {"item": item}, fn)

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
                note = f"Your access covers only the {g.describe(self.memory.cameras())['history']}."
            return {"events": out, **({"note": note} if note else {}), "_returned": len(out)}
        return self._run(grant, "recent_events", {"hours": hours, "room": room}, fn)

    async def ask_home(self, grant: Optional[Grant], question: str) -> Dict[str, Any]:
        async def fn(v: PolicyView, g: Grant, now):
            self._need_detail(g, "summary", "questions about the home")
            if g.detail == "full":
                a = await ask(question, v, llm=self.llm, now=now, tz=self.tz)  # type: ignore[arg-type]
            else:
                intent, label, facts, det = gather(question, v, now, self.tz)  # type: ignore[arg-type]
                a = Answer(det, "deterministic", intent, label, facts)
            return {"answer": a.text, "phrased_by": a.model or a.source,
                    "sources": [f.text for f in a.facts if not a.citations or f.id in a.citations][:12],
                    **({"warnings": a.warnings} if a.warnings else {}), "_returned": len(a.facts)}
        return await self._arun(grant, "ask_home", {"question": question}, fn)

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
            return {"recap": r.text, "phrased_by": r.model or ("deterministic" if r.source == "fallback" else r.source),
                    "totals": r.stats, **({"warnings": r.warnings} if r.warnings else {}),
                    "_returned": len(r.facts)}
        return await self._arun(grant, "daily_recap", {"date": date}, fn)
