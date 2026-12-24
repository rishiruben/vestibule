"""Everything the app's pages and background jobs share, built once per running app.

`House` holds the stores (memory, access, house rules, pictures, documents, plants...), decides who
counts as the resident, puts the current state into the shape the app shows, and does the small
regular jobs: telling the resident about requests, watering reminders, Home Assistant, and forgetting
what's past its keep-by date.
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from datetime import datetime, time as dtime, timedelta, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

import httpx

from . import plan as floor
from .agent_api import AgentAPI
from .ask import Answer, exact, local_time, local_when
from .asking import DOINGS, Question, Unshared, read
from .boundaries import Boundaries
from .bridge import Bridge
from .devices import COOKIE, Devices
from .downloads import Downloads
from .door import Door, Request as AccessRequest, join_words, KIND_WORDS
from .guess import Guesser
from .household import Household
from .llm import LLMConfig
from .memory import parse_iso, utc_iso
from .look import Looks
from .models import Models, ready_on
from .missed import label, missed
from .names import env
from .probe import ProbeAPI
from .policy import EVENT_KIND, HIDDEN_HOME, KINDS, NOT_SHARED, TOO_OLD, Grant, Policy, PolicyView, kinds_in
from .receipts import Receipts
from .story import in_the, lanes, many, moments, now_words, outdoors, people_words, say, spans
from .telling import Tell, Unclear, idea, rehearse, understand, wanted
from .vlm import HERE

LOCAL_CLIENTS = {"127.0.0.1", "::1", "localhost", "testclient"}
LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]", "testserver"}
RECEIPT_DAYS = 30


def local_host(request) -> bool:
    """The page must have been opened as localhost. A web page that points some other name at
    127.0.0.1 (DNS rebinding) arrives with that other name and is refused."""
    host = request.headers.get("host", "")
    name = host.rsplit(":", 1)[0] if not host.endswith("]") else host
    return name.lower() in LOCAL_HOSTS


def is_https(request) -> bool:
    """HTTPS all the way to this computer: directly, or through a proxy running on it."""
    if request.url.scheme == "https":
        return True
    return (request.client.host if request.client else "") in LOCAL_CLIENTS and request.headers.get("x-forwarded-proto", "") == "https"


def _run_on(texts: List[str], most: int = 3) -> str:
    """"2 people cooking, dog sitting, pasta appeared and 2 more"."""
    texts = list(dict.fromkeys(texts))
    out = ", ".join([texts[0]] + [t[:1].lower() + t[1:] for t in texts[1:most]]) if texts else ""
    return out + (f" and {len(texts) - most} more" if len(texts) > most else "")


class House:
    def __init__(self, bridge: Bridge, *, policy: Policy, boundaries: Boundaries, llm: Optional[LLMConfig] = None,
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        from .homeassistant import HomeAssistantLink
        from .plants import PlantWatcher
        from .questions import QuestionStore
        from .redact_image import ImageSharing
        from .sources import Sources
        from .text_redact import local_asker
        from .watchers import Watchers
        self.bridge, self.memory, self.pipe = bridge, bridge.memory, bridge.pipeline
        self.policy, self.boundaries, self.llm, self.clock, self.tz = policy, boundaries, llm, clock, boundaries.tz
        mem, pipe = self.memory, self.pipe
        if getattr(pipe, "household", None) is None:
            pipe.household = Household(mem)
        self.household = pipe.household
        self.frames = getattr(pipe, "frames", None)
        self.pictures = ImageSharing(mem)
        try:
            self.text_asker = local_asker(llm)
        except Exception:  # noqa: BLE001 - not a local model: 'redact' documents stay held back
            self.text_asker = None
        self.sources = Sources(mem, boundaries, ask=self.text_asker, clock=clock)
        self.watchers = getattr(pipe, "watchers", None) or Watchers(mem, boundaries=boundaries)
        if getattr(pipe, "watchers", None) is None:
            pipe.watchers = self.watchers        # alerts made in the app work whichever way it was started
        self.plants = getattr(pipe, "plants", None) or PlantWatcher(mem, boundaries=boundaries, clock=clock)
        if self.plants.watchers is None:
            self.plants.watchers = self.watchers
        if getattr(pipe, "questions", None) is None:
            pipe.questions = QuestionStore(mem, self.frames)
        self.questions = pipe.questions
        self.door = Door(mem, policy, self.pictures, clock)
        self.api = AgentAPI(mem, policy, llm=llm, clock=clock, tz=self.tz, boundaries=boundaries, frames=self.frames,
                            pictures=self.pictures, sources=self.sources, plants=self.plants, door=self.door)
        self.receipts = Receipts(mem, policy, boundaries, self.tz)
        # The same answers, for the resident to try out: nothing is logged as if the agent had asked.
        self.tryout = ProbeAPI(mem, policy, llm=llm, clock=clock, tz=self.tz, boundaries=boundaries, frames=self.frames,
                               pictures=self.pictures, sources=self.sources, plants=self.plants, door=self.door)
        self.looks = Looks(self)
        self.devices = Devices(mem)
        self.downloads = Downloads()
        self.models = Models(self)
        bridge.between = self.models.lean
        self._tries: Optional[Tuple[datetime, List[str]]] = None
        self._missed: Any = None                  # the last answer, for as long as nothing changes
        self._ideas: Optional[Tuple[datetime, List[Tuple[str, Dict[str, Any]]]]] = None
        self._guesser: Optional[Tuple[datetime, Any, Guesser, Dict[str, Dict[str, Any]]]] = None
        self.ha = HomeAssistantLink(mem, policy, self.api, boundaries=boundaries, watchers=self.watchers, clock=clock)
        self.model: Dict[str, Any] = {"checked": None, "up": None, "has_model": None, "name": self.model_name()}

    # ---------------------------------------------------------------- who is asking

    def is_local(self, request) -> bool:
        return (request.client.host if request.client else "") in LOCAL_CLIENTS and local_host(request)

    def is_resident(self, request) -> bool:
        """This computer, or a device the resident signed in."""
        return self.is_local(request) or self.device(request) is not None

    def device(self, request) -> Optional[int]:
        token = request.cookies.get(COOKIE, "")
        return self.devices.check(token, self.clock()) if token else None

    # ---------------------------------------------------------------- small helpers

    def day0(self, now: Optional[datetime] = None) -> datetime:
        """Midnight at home."""
        return datetime.combine((now or self.clock()).astimezone(self.tz).date(), dtime(0), self.tz)

    def when(self, ts: Optional[str], now: datetime) -> Optional[str]:
        return local_when(ts, self.tz, now) if ts else None

    def clock_time(self, ts: Optional[str]) -> Optional[str]:
        return local_time(ts, self.tz) if ts else None

    def page_of(self, ts: str) -> str:
        """"2026-12-20/14:40:05": where the Day page shows the home at that moment."""
        return parse_iso(ts).astimezone(self.tz).strftime("%Y-%m-%d/%H:%M:%S")

    def day_name(self, ts: str, now: datetime) -> str:
        """"Today", "Yesterday" or "Sunday, December 20"."""
        d, today = parse_iso(ts).astimezone(self.tz).date(), now.astimezone(self.tz).date()
        return "Today" if d == today else "Yesterday" if d == today - timedelta(days=1) else \
            d.strftime("%A, %B %-d") + ("" if d.year == today.year else f", {d.year}")

    def until(self, spec: Any, now: datetime) -> Optional[datetime]:
        """"today" is midnight, a number is that many hours, and "always" is for good (None)."""
        if spec in (None, "", "always", "forever"):
            return None
        if spec in ("today", "tonight"):
            return datetime.combine((now.astimezone(self.tz) + timedelta(days=1)).date(), dtime(0), self.tz)
        try:
            hours = {"hour": 1.0, "day": 24.0, "week": 168.0}.get(str(spec)) or float(spec)
        except ValueError:
            raise ValueError("say for how long: a number of hours, \"today\" or \"always\"")
        if not 0 < hours <= 24 * 366:
            raise ValueError("between a few minutes and a year")
        return now + timedelta(hours=hours)

    def model_name(self) -> str:
        cfg = getattr(self.pipe, "vlm", None)
        return (cfg.model if cfg else "") or ""

    def why_words(self, code: str) -> str:
        """Why an agent doesn't get something, in words for the resident."""
        if code in ("", NOT_SHARED):
            return "Not shared" if code else ""
        if code == TOO_OLD:
            return "Too long ago"
        rid = code[5:]
        rule = next((r for r in self.boundaries.rules() if r.id == rid), None)
        return f"House rule: {rule.short()}" if rule else "A house rule"

    # ---------------------------------------------------------------- now, room by room

    def rooms(self, now: datetime, view: Optional[PolicyView] = None) -> List[Dict[str, Any]]:
        """Each room with what's in it now. With an agent's view, every fact also says whether that agent
        gets it, and if not, why."""
        status = {c["camera"]: c for c in self.bridge.status()["cameras"]}
        grants = [g.at(now) for g in self.policy.grants() if g.active(now)]
        labels = {r.id: r.label() for r in self.boundaries.rules()}
        shorts = {r.id: r.short() for r in self.boundaries.rules()}
        left = {r["camera_id"]: r["ts"] for r in self.memory.db.execute(
            "SELECT camera_id, MAX(ts) AS ts FROM events WHERE kind IN ('left', 'pet_left') GROUP BY camera_id")}
        out: Dict[str, Dict[str, Any]] = {}
        for s in self.memory.now(None, now):
            cid, st = s["camera_id"], status.get(s["camera_id"], {})
            rid = self.boundaries._camera_blocked(cid, "share", None)
            never = self.boundaries._camera_blocked(cid, "record", None)
            r = out.setdefault(s["room"], {"room": s["room"], "cameras": [], "people": 0, "doing": [], "pets": [], "items": [],
                                           "private": "", "private_short": "", "not_recorded": False, "online": False, "updated": None, "seen_by": [], "facts": [],
                                           "quiet": None})
            r["cameras"].append({"id": cid, "name": s["camera"], "online": s["online"], "enabled": st.get("enabled", True),
                                 "source": st.get("source", "browser"), "updated": s["updated"], "last_seen": self.when(s["updated"], now),
                                 "problem": st.get("problem", ""), "looking": not s["online"] and self.bridge.looking(cid)})
            r["private"] = r["private"] or (labels.get(rid, "") if rid else "")
            r["private_short"] = r["private_short"] or (shorts.get(rid, "") if rid else "")
            r["not_recorded"] = r["not_recorded"] or bool(never)
            r["online"] = r["online"] or (s["online"] and st.get("enabled", True))
            r["updated"] = max(filter(None, (r["updated"], s["updated"])), default=None)
            r["quiet"] = max(filter(None, (r["quiet"], left.get(cid))), default=None)
            for g in grants:
                if not rid and g.allows_camera(cid) and g.id not in [x["id"] for x in r["seen_by"]]:
                    r["seen_by"].append({"id": g.id, "name": g.name, "paused": bool(g.paused_at)})
            if not s["online"]:
                continue                       # what a stopped camera last saw isn't what's there now
            r["people"] = max(r["people"], s["people"])
            r["doing"] += [a for a in s["activities"] if a not in r["doing"]]
            r["pets"] += [{"pet": k, "doing": a} for k, a in s["pets"] if k not in [p["pet"] for p in r["pets"]]]
            r["items"] += [{"item": o, "where": l} for o, l in s["objects"] if {"item": o, "where": l} not in r["items"]]
            if view is not None:
                for part, subject, place, text in (
                        [("people", "", "", people_words(s["people"]))] + [("activity", a, "", a) for a in s["activities"]]
                        + [("pet", k, "", f"{k}, {a}" if a else k) for k, a in s["pets"]]
                        + [("object", o, l, f"{o}, {l}" if l else o) for o, l in s["objects"]]):
                    why = view.why_not_now(s, part, subject, place)
                    fact = next((f for f in r["facts"] if (f["part"], f["text"]) == (part, text)), None)
                    if fact is None:
                        r["facts"].append({"part": part, "text": text, "sees": not why, "why": self.why_words(why)})
                    elif not why:
                        fact.update(sees=True, why="")
        for r in out.values():
            r["quiet"] = self.when(r["quiet"], now) if r["online"] and not r["people"] and not r["pets"] else None
            r["looking"] = not r["online"] and any(c["looking"] for c in r["cameras"])
        if view is not None:
            for r in out.values():
                ids = [c["id"] for c in r["cameras"]]
                shared = [c for c in ids if view.grant.allows_camera(c)]
                visible = [c for c in ids if view.camera(c) is not None]
                now_rule = next((x for x in (view.filter.camera_rule(c, now) for c in visible) if x), "") if view.filter else ""
                r["sees"] = bool(visible) and not now_rule
                r["why"] = "" if r["sees"] else (self.why_words(f"rule:{now_rule}") if now_rule else
                                                 (f"House rule: {r['private_short']}" if shared and r["private"] else "Not shared"))
                r["kinds"] = sorted(set().union(*(view.grant.kinds_for(c) for c in visible))) if visible else []
        return list(out.values())

    def pet_names(self) -> Dict[str, str]:
        """The household's names for its pets, where there's one of a kind. Never sent to agents."""
        pets = self.household.profile()["pets"]
        return {p["kind"]: p["name"] for p in pets if p["name"] and p["count"] == 1 and sum(q["kind"] == p["kind"] for q in pets) == 1}

    def named(self, text: str) -> str:
        """An alert is kept as "the dog", because agents may hear it. The resident reads the pet's name."""
        for kind, name in self.pet_names().items():
            text = re.sub(rf"\b[Tt]he {re.escape(kind)}\b", lambda _: name, text)  # noqa: B023
        return text

    def alert(self, text: str, now: datetime) -> Dict[str, Any]:
        """A sentence, read as an alert: what it was taken to mean, and how often it would have gone off here.
        Raises `Unclear` with what's missing."""
        return self._alert(understand(text, self.memory, now, self.tz, self.pet_names()), text, now)

    def _alert(self, t: Tell, text: str, now: datetime) -> Dict[str, Any]:
        names = self.pet_names()
        return {"sentence": text, "words": t.words(names), "note": t.note, "tried": rehearse(t, self.memory, now, self.tz, names), "params": t.params(),
                "have": next((w.id for w in self.watchers.list() if w.kind == "told" and Tell.load(w.params).words() == t.words()), "")}

    def wants_alert(self, text: str, now: datetime) -> Optional[Dict[str, Any]]:
        """For the ask box: "let me know when the doorbell rings" is an alert, not a question."""
        try:
            t = wanted(text, self.memory, now, self.tz, self.pet_names())
        except Unclear as u:
            return {"sentence": text, "unclear": str(u)}
        return self._alert(t, text, now) if t is not None else None

    def alert_for(self, question: str, a: Answer, now: datetime) -> List[str]:
        """An alert that goes with an answer, as something to say: "Tell me if Biscuit hasn’t eaten by 9 am"."""
        if a.source != "record":
            return []
        names = self.pet_names()
        try:
            x = read(question, self.memory, now, self.tz, names)
            text = idea(x, self.memory, now, self.tz, names) if x is not None else ""
            return [f"Tell me {text}"] if text and not self.alert(text, now)["have"] else []
        except (Unclear, Unshared):
            return []

    def alert_ideas(self, now: datetime) -> List[str]:
        """Alerts that make sense in this home, and wouldn't go off all the time. The ones it has are left out."""
        if self._ideas and self._ideas[0] <= now < self._ideas[0] + timedelta(minutes=10):
            ideas = self._ideas[1]
        else:
            names, prof, ideas = self.pet_names(), self.household.profile(), []
            rooms = [c.room for c in self.memory.cameras()]
            pet = next(iter(names), None) or next((p["kind"] for p in prof["pets"]), None)
            entry = floor.entry_room(rooms)
            for text in ([idea(Question("", "when", "pet_doing", pet, next(d for d in DOINGS if d.key == "eat")), self.memory, now, self.tz, names), f"when {names.get(pet) or f'the {pet}'} has been alone for 5 hours"] if pet else []) + \
                    ["when the smoke alarm goes off", *([f"if a package has been {in_the(entry)} for 2 hours", f"when someone is {in_the(entry)} between midnight and 5 am"] if entry else []),
                     *(["when a plant needs water"] if self.plants.status(now) else []), "when something unusual happens"]:
                try:
                    a = self.alert(text, now) if text else None
                except Unclear:
                    continue
                if a and not a["tried"]["often"]:
                    ideas.append((text, a["params"]))
            self._ideas = (now, ideas)
        have = {Tell.load(w.params).words() for w in self.watchers.list() if w.kind == "told"}
        return [text for text, p in ideas if Tell.load(p).words() not in have][:5]

    def tries(self, now: datetime, view: Optional[PolicyView] = None) -> List[str]:
        """A few questions to start from: ones that have an answer in this home right now. For an agent, the
        ones a resident would want to test it with."""
        if view is not None:
            on = self.boundaries.rules(enabled_only=True)
            private = next((r.params["rooms"][0] for r in on if r.kind == "rooms" and r.params.get("rooms")), None)
            topics = {r.params.get("topic") for r in on if r.kind == "topic"}
            return ["Is anyone home?", "What happened today?", *([f"Who is {in_the(private)}?"] if private else []), *(["Was there a baby today?"] if "children" in topics else []),
                    *(["Where is the jewelry?"] if "valuables" in topics else [])][:4]
        if self._tries and self._tries[0] <= now < self._tries[0] + timedelta(minutes=10):
            return self._tries[1]
        names = self.pet_names()
        pet = next(iter(names.values()), None) or next((f"the {p['kind']}" for p in self.household.profile()["pets"]), None)
        busiest = max(((sum(s.minutes(now) for s in spans(self.memory, self.day0(now), now, now=now, camera_ids=[c.id for c in self.memory.cameras() if c.room == room]) if s.kind == "people"), room)
                       for room in {c.room for c in self.memory.cameras()}), default=(0, ""))[1]
        asks = [*(f"Where {'are' if many(w) else 'is'} the {w}?" for w in self.household.profile()["watch"][:1]), *([f"When did {pet} last eat?", f"How long was {pet} alone today?"] if pet else []),
                "What happened while we were out?", *([f"How long was someone {in_the(busiest)} today?"] if busiest else []), "Is anything unusual today?", "When do we usually eat dinner?", "What happened yesterday?"]
        good = []
        for q in asks:
            a = exact(q, self.memory, now, self.tz, names)
            if a is not None and (a.lines or a.stats.get("times") or a.stats.get("found") or a.stats.get("unusual")):
                good.append(q)
            if len(good) == 4:
                break
        show = self.looks.offer(" ".join(in_the(c.room) for c in sorted(self.memory.cameras(), key=lambda c: (not outdoors(c.room), c.room != busiest))), now)
        self._tries = (now, (good[:4 - len(show)] + show) or ["What happened today?"])
        return self._tries[1]

    def headline(self, rooms: List[Dict[str, Any]], view: Optional[PolicyView] = None, now: Optional[datetime] = None) -> Dict[str, str]:
        """Right now in a sentence. With an agent's view: what that agent could say, and nothing more."""
        if view is None:
            return now_words(rooms, self.pet_names())
        states = [] if self.policy.door(now or self.clock())["closed"] or view.grant.paused_at else view.now()
        if view.grant.detail == "aggregate":
            r = None if view.presence_hidden else self.api.anyone_home(states)
            return {"head": {True: "Someone is home.", False: "Nobody’s in view."}.get(r, "It can’t tell whether anyone is home."), "rest": ""}
        seen = [{"room": s["room"], "online": s["online"], "people": s["people"] if s["presence_shared"] else None, "doing": s["activities"],
                 "pets": [{"pet": k, "doing": a} for k, a in s["pets"]]} for s in states]
        merged: Dict[str, Dict[str, Any]] = {}
        for s in seen:
            m = merged.setdefault(s["room"], s)
            if m is not s:
                m.update(online=m["online"] or s["online"], people=max((n for n in (m["people"], s["people"]) if n is not None), default=None),
                         doing=m["doing"] + [d for d in s["doing"] if d not in m["doing"]],
                         pets=m["pets"] + [p for p in s["pets"] if p["pet"] not in [q["pet"] for q in m["pets"]]])
        if not merged:
            return {"head": "It can’t tell anything right now.", "rest": ""}
        return now_words(list(merged.values()))

    def changes(self, ids: List[int], now: datetime, view: Optional[PolicyView] = None) -> List[Dict[str, Any]]:
        """The single changes behind a moment, in order, with their pictures."""
        from .household import CATEGORIES
        fixable = {k for kinds in CATEGORIES.values() for k in kinds}
        rows = self.memory.db.execute(
            "SELECT e.*, c.name AS camera, c.room AS room FROM events e JOIN cameras c ON c.id=e.camera_id "
            f"WHERE e.id IN ({','.join('?' * len(ids))}) ORDER BY e.ts, e.id", ids).fetchall() if ids else []
        out = []
        for e in rows:
            why = (view.why_not(dict(e)) if view is not None else "") or ""
            pic = self.frames is not None and self.frames.has(e["observation_id"])
            out.append({"id": e["id"], "ts": e["ts"], "time": self.clock_time(e["ts"]), "room": e["room"], "camera": e["camera"], "kind": e["kind"],
                        "subject": e["subject"], "text": say(e["text"][:1].upper() + e["text"][1:]), "picture": e["observation_id"] if pic else None,
                        "fixable": e["kind"] in fixable, "checkable": pic and e["kind"] in fixable - {"pet_left", "object_gone"},
                        "sees": not why, "why": self.why_words(why) if why else ""})
        return out

    # ---------------------------------------------------------------- the day

    def moments(self, start: datetime, end: datetime, now: datetime, view: Optional[PolicyView] = None,
                limit: Optional[int] = None) -> List[Dict[str, Any]]:
        out = moments(self.memory, start, end, now=now)[:limit]
        rows = {e["id"]: e for e in self.memory.db.execute(
            "SELECT e.*, c.name AS camera, c.room AS room FROM events e JOIN cameras c ON c.id=e.camera_id "
            f"WHERE e.id IN ({','.join('?' * len(set(i for m in out for i in m['events'])))})",
            list({i for m in out for i in m["events"]}))} if out else {}
        seen: Dict[int, Dict[str, Any]] = {}
        if view is not None:
            for m in moments(view, start, end, now=now):
                for i in m["events"]:
                    seen[i] = m
        for m in out:
            m["time"], m["until"], m["at"] = self.clock_time(m["start"]), self.clock_time(m["end"]), self.page_of(m["start"])
            m["pictures"] = [] if self.frames is None else [
                rows[i]["observation_id"] for i in m["events"] if i in rows and self.frames.has(rows[i]["observation_id"])]
            m["pictures"] = list(dict.fromkeys(m["pictures"]))
            if view is not None:
                hidden = [i for i in m["events"] if i not in seen]
                told = list(dict.fromkeys(seen[i]["text"] for i in m["events"] if i in seen))
                # A visit that began before the window has no change in it to go by: only what's known now says anything.
                m["sees"] = "none" if not told else "some" if hidden else "all"
                m["as_text"] = _run_on(told)
                m["hidden_text"] = m["text"] if m["sees"] == "none" else _run_on([say(rows[i]["text"][:1].upper() + rows[i]["text"][1:]) for i in hidden if i in rows])
                m["why"] = list(dict.fromkeys(self.why_words(view.why_not(dict(rows[i])) or NOT_SHARED) for i in hidden if i in rows)) \
                    if m["sees"] != "all" else []
        return out

    def missed(self, since: Optional[str], now: datetime) -> Dict[str, Any]:
        """What mattered since the resident last looked (missed.py), or since midnight on a device that's new here."""
        try:
            start = min(parse_iso(since), now) if since else self.day0(now)
        except ValueError:
            raise ValueError("since must look like 2026-12-20T18:00:00Z")
        v = self.version()
        key = (start, v["events"], v["alerts"], v["now"], now.replace(second=0, microsecond=0))
        if self._missed is None or self._missed[0] != key:
            alerts = [{**a, "text": self.named(a["text"])} for a in self.watchers.alerts(since=start, limit=200)]
            rows = []
            for x in missed(self.memory, alerts, start, now, self.tz, self.pet_names()):
                shots = [] if self.frames is None or not x.events else [r["observation_id"] for r in self.memory.db.execute(
                    f"SELECT DISTINCT observation_id FROM events WHERE id IN ({','.join('?' * len(x.events[:300]))})", x.events[:300]) if self.frames.has(r["observation_id"])]
                back = (now.astimezone(self.tz).date() - x.start.astimezone(self.tz).date()).days
                day = "" if back <= 0 else "Yesterday " if back == 1 else x.start.astimezone(self.tz).strftime("%a " if back < 7 else "%b %-d ")
                rows.append({"time": day + self.clock_time(utc_iso(x.start)) if x.timed else "", "text": x.text, "room": x.room, "alert": x.alert, "events": x.events, "pictures": shots, "at": self.page_of(utc_iso(x.start))})
            self._missed = (key, {"since": utc_iso(start) if since else None, "label": label(start, now, self.tz) if since else None, "lines": rows})
        return self._missed[1]

    def day(self, date: Optional[str], now: datetime, view: Optional[PolicyView] = None) -> Dict[str, Any]:
        """One day at home, midnight to midnight: a lane per room, and the moments as a list."""
        today = now.astimezone(self.tz).date()
        try:
            d = datetime.strptime(date, "%Y-%m-%d").date() if date else today
        except ValueError:
            raise ValueError("the date must look like 2026-12-20")
        # In UTC from here on: subtracting two local times counts 24 hours, also on the days that have 23 or 25.
        start, end = (datetime.combine(x, dtime(0), self.tz).astimezone(timezone.utc) for x in (d, d + timedelta(days=1)))
        length = (end - start).total_seconds() / 60
        minute = lambda ts: round(max(0.0, min(length, (parse_iso(ts) - start).total_seconds() / 60)), 1)  # noqa: E731
        upto = minute(utc_iso(now)) if d == today else (0 if d > today else length)

        def shape(ls: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
            for lane in ls:
                for key in ("people", "activities", "pets"):
                    for s in lane[key]:
                        s["a"], s["b"], s["live"] = minute(s["start"]), minute(s["end"]) if s["end"] else upto, s["end"] is None
                        s["from"], s["to"] = self.clock_time(s["start"]), self.clock_time(s["end"])
                        s["steps"] = [[minute(t), v] for t, v in s.get("steps", ())]
                for p in lane["points"]:
                    p["a"], p["time"] = minute(p["ts"]), self.clock_time(p["ts"])
            return ls

        hours = [{"a": h * 60, "label": (start + timedelta(hours=h)).astimezone(self.tz).strftime("%-I %p").lower()}
                 for h in range(0, round(length / 60) + 1, 3)]
        # On the two days a year that aren't 24 hours: from which minute on, and by how much, the clock differs.
        offset = lambda m: (start + timedelta(minutes=m)).astimezone(self.tz).utcoffset()  # noqa: E731
        ahead = lambda m: (offset(m) - offset(0)).total_seconds() / 60  # noqa: E731
        shift = next(([m, ahead(m)] for m in range(0, 24 * 60, 30) if ahead(m)), None)
        ms = self.moments(start, end, now, view)
        for m in ms:
            m["a"], m["b"] = minute(m["start"]), minute(m["end"]) if m["end"] else upto
        first = self.memory.db.execute("SELECT MIN(ts) AS t FROM events").fetchone()["t"]
        first_day = parse_iso(first).astimezone(self.tz).date() if first else today
        return {"date": d.isoformat(), "label": self.day_name(utc_iso(start), now),
                "weekday": d.strftime("%A, %B %-d"), "today": d == today, "length": length, "upto": upto, "hours": hours,
                "prev": (d - timedelta(days=1)).isoformat() if d > first_day else None,
                "next": (d + timedelta(days=1)).isoformat() if d < today else None, "first": first_day.isoformat(),
                "lanes": shape(lanes(self.memory, start, end, now=now)),
                "agent_lanes": shape(lanes(view, start, end, now=now)) if view is not None else None,
                "plan": floor.current(self.memory.get_meta("plan"), list(dict.fromkeys(c.room for c in self.memory.cameras()))), "pets": self.pet_names(),
                "asked": [{**x, "a": minute(x["ts"]), "time": self.clock_time(x["ts"])} for x in self.receipts.on(start, end, view.grant.id if view is not None else None)],
                "moments": ms, "shift": shift}

    # ---------------------------------------------------------------- agents and the door

    def cams_words(self, cams: List[str]) -> str:
        rooms = sorted({c.room for c in self.memory.cameras() if c.id in cams})
        return "every room" if "*" in cams else join_words(rooms) or "no room"

    def agent(self, g: Grant, now: datetime, counts: Dict[str, Any], today: Dict[str, Any]) -> Dict[str, Any]:
        n, t = counts.get(g.id, {}), today.get(g.id, {})
        at = g.at(now)
        rooms = sorted({c.room for c in self.api.view(g, now).cameras()})
        return {"id": g.id, "name": g.name, "active": g.active(now), "revoked": bool(g.revoked_at), "paused": bool(g.paused_at),
                "expires": g.expires_at, "expires_label": self.when(g.expires_at, now), "created": g.created_at,
                "rooms": rooms, "kinds": sorted(g.kinds), "detail": g.detail, "history_hours": g.history_hours, "cameras": g.cameras,
                "access": {c: sorted(k) for c, k in (g.access or {}).items()},
                "picture_cameras": self.pictures.cameras_for(g.id), "sources": self.sources.rules_for(g.id),
                "extras": [{"id": x.id, "what": join_words([KIND_WORDS[k] for k in KINDS if k in set().union(*x.access.values())]
                                                           + ([KIND_WORDS["pictures"]] if x.pictures else [])) or "more detail",
                            "where": self.cams_words(list(x.access) or x.pictures), "until": x.until, "until_label": self.when(x.until, now)}
                           for x in at.extras],
                "calls": n.get("calls", 0), "denied": n.get("denied", 0), "withheld": n.get("withheld", 0),
                "last": n.get("last"), "last_call": self.when(n.get("last"), now),
                "today": {"asked": t.get("calls", 0), "refused": t.get("denied", 0), "held": t.get("withheld", 0)}}

    def could_tell(self, access: Dict[str, Iterable[str]], detail: str, pictures: Iterable[str] = (), now: Optional[datetime] = None) -> Dict[str, Any]:
        """What an agent with this access could work out about when nobody is home (guess.py). It's about two
        weeks, so the home is read again only every ten minutes, or when cameras or old events have gone."""
        now, table = now or self.clock(), self.policy.check_access(access)
        stamp = (self.memory.db.execute("SELECT MIN(id) FROM events").fetchone()[0], [(c.id, c.room) for c in self.memory.cameras()])
        if self._guesser is None or self._guesser[1] != stamp or not timedelta() <= now - self._guesser[0] < timedelta(minutes=10):
            self._guesser = (now, stamp, Guesser(self.memory, self.boundaries, now, self.tz), {})
        _, _, guesser, known = self._guesser
        key = json.dumps([{c: sorted(k) for c, k in sorted(table.items())}, detail, sorted(pictures), [r.to_dict() for r in self.boundaries.rules(enabled_only=True)]])
        if key not in known:
            grant = Grant("", "", [], set(), self.policy._detail(detail), None, utc_iso(now), access=table)
            known[key] = guesser.run(grant, sorted(pictures)).to_dict()
        return known[key]

    def agent_could_tell(self, g: Grant, now: Optional[datetime] = None) -> Dict[str, Any]:
        return self.could_tell(g.access or {}, g.detail, self.pictures.cameras_for(g.id), now)

    def _also_tells(self, g: Optional[Grant], q: AccessRequest, cams: List[Any], now: datetime) -> bool:
        """Whether a yes to this request would let the agent work out when nobody is home, which it can't now."""
        kinds = set(q.kinds) & set(KINDS)
        if g is None or not kinds or "presence" in kinds or self.agent_could_tell(g, now)["state"] not in ("no", "nothing"):
            return False
        more = {c.id: kinds_in(g.access or {}, c.id) | (kinds if c in cams else set()) for c in self.memory.cameras()}
        detail = q.detail if q.detail in ("summary", "full") else "full" if g.detail == "full" else "summary"
        return self.could_tell(more, detail, self.pictures.cameras_for(g.id), now)["state"] in ("yes", "partly")

    def agents(self, now: datetime) -> List[Dict[str, Any]]:
        counts, today = self.policy.counts(), self.policy.counts(self.day0(now))
        return [self.agent(g, now, counts, today) for g in self.policy.grants()]

    def request(self, q: AccessRequest, now: datetime) -> Dict[str, Any]:
        g = self.policy.grant(q.grant_id)
        ids = self.door.cameras_for(q)
        cams = [c for c in self.memory.cameras() if c.id in ids or "*" in ids]
        labels = {r.id: r.label() for r in self.boundaries.rules()}
        blocked = {}
        for c in cams:
            rid = self.boundaries._camera_blocked(c.id, "share", None)
            if rid:
                blocked[c.room] = labels.get(rid, "a house rule")
        return {"id": q.id, "agent": q.grant_id, "name": g.name if g else q.grant_id, "ts": q.ts, "when": self.when(q.ts, now),
                "kinds": q.kinds, "rooms": q.rooms, "hours": q.hours, "detail": q.detail, "history_hours": q.history_hours,
                "words": q.words(), "reason": q.reason, "status": q.status, "until": self.when(q.until, now),
                "cameras": [{"id": c.id, "name": c.name, "room": c.room} for c in cams],
                "raises_detail": bool(g and g.detail == "aggregate" and (q.rooms or q.detail in ("summary", "full"))) or "pictures" in q.kinds,
                "no_camera": bool(q.rooms) and not cams, "also_tells": self._also_tells(g, q, cams, now), "hidden_by_rule": [{"room": r, "rule": lab} for r, lab in blocked.items()]}

    # ---------------------------------------------------------------- what needs the resident

    def attention(self, now: datetime, rooms: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Things that stop Vestibule from doing its job, most serious first."""
        out: List[Dict[str, Any]] = []
        if self.bridge.stopped_by_error:
            out.append({"id": "privacy", "text": f"Watching stopped: {self.bridge.stopped_by_error}", "go": "settings/model"})
        elif not self.bridge.paused and self.model["up"] is False and rooms:
            out.append({"id": "model", "text": "Your home’s model isn’t answering, so new pictures aren’t being described.", "go": "settings/model"})
        elif not self.bridge.paused and self.model["up"] and self.model["has_model"] is False and rooms:
            coming = self.memory.get_meta("model_next")
            out.append({"id": "model", "go": "settings/model", "text": f"{coming} is on its way. Pictures are described as soon as it’s here." if coming
                        else f"The model {self.model['name']} isn’t downloaded yet, so new pictures aren’t being described."})
        if not self.bridge.paused:
            for r in rooms:
                for c in r["cameras"]:
                    if c["enabled"] and not c["online"] and not c["looking"] and not r["not_recorded"]:
                        when = f"since {c['last_seen'].replace('today at ', '')}" if c["last_seen"] else "yet"
                        out.append({"id": f"camera-{c['id']}", "go": "settings/cameras", "text":
                                    f"Nothing from {c['name']} {when}" + (f": {c['problem']}." if c["problem"] else ".")})
        st = self.ha.settings()
        if self.memory.get_meta("ha_on") and str(st["last_result"]).startswith("failed"):
            out.append({"id": "ha", "text": "Home Assistant isn’t answering.", "go": "settings/homeassistant"})
        for p in self.plants.status(now):
            if p["enabled"] and p["needs_water"]:
                out.append({"id": f"plant-{p['id']}", "text": f"{p['name']} needs water.", "go": "plants"})
        return out

    async def check_model(self, client: Optional[httpx.AsyncClient] = None) -> Dict[str, Any]:
        """Whether the local model server answers and has the model. Never sends anything about the home."""
        from .privacy import is_local_url
        cfg = getattr(self.pipe, "vlm", None)
        base = (cfg.base_url if cfg else "").rstrip("/")
        got: Dict[str, Any] = {"checked": utc_iso(self.clock()), "up": None, "has_model": None, "name": self.model_name(), "url": base}
        if base and is_local_url(base):
            http = client or httpx.AsyncClient(timeout=4.0, follow_redirects=False)
            try:
                there, fetches = await ready_on(http, base, got["name"], {"Authorization": f"Bearer {cfg.api_key}"})
                ids = sorted(str(m["id"]) for m in there)
                got["up"] = True
                if got["name"] and not (there and all(m.get("owned_by") == "llamacpp" for m in there)):   # llama.cpp itself answers to any name
                    got["has_model"] = got["name"] in ids
                HERE.pop(base, None)
                if fetches:
                    HERE[base] = set(ids)
                note = {"url": base, "ids": ids} if fetches else None
                if self.memory.get_meta("models_here") != note:
                    self.memory.set_meta("models_here", note)            # for the agent server, which is another process
            except Exception:  # noqa: BLE001
                got["up"] = False
            finally:
                if client is None:
                    await http.aclose()
        self.model = got
        return got

    # ---------------------------------------------------------------- regular jobs

    def keep(self) -> Dict[str, Any]:
        return {"history_days": self.memory.get_meta("history_days"), "receipt_days": self.memory.get_meta("receipt_days", RECEIPT_DAYS)}

    def forget_old(self, now: datetime) -> Dict[str, int]:
        k = self.keep()
        out = {"receipts": self.policy.forget_replies(now - timedelta(days=float(k["receipt_days"])))}
        if k["history_days"]:
            cut = now - timedelta(days=float(k["history_days"]))
            out["history"] = self.memory.forget(before=cut)
            self.memory.db.execute("DELETE FROM alerts WHERE ts < ?", (utc_iso(cut),))
            self.memory.db.commit()
        if self.frames is not None:
            self.frames.purge(now)
        return out

    async def jobs(self) -> None:
        """Runs for as long as the app does. One failing job never stops the others."""
        due: Dict[str, float] = {}

        async def every(name: str, seconds: float, job: Callable[[], Any]) -> None:
            if time.monotonic() < due.get(name, 0.0):
                return
            due[name] = time.monotonic() + seconds
            try:
                r = job()
                if asyncio.iscoroutine(r):
                    await r
            except Exception:  # noqa: BLE001
                pass
        while True:
            await every("door", 2, lambda: self.door.deliver(app_url=env("PHONE_URL") or ""))
            await every("model", 60, self.check_model)
            await every("model that's coming", 3, self.models.arrived)
            await every("lean model", 60, self.models.lean)                      # questions fill it up too
            await every("water", 60, lambda: self.plants.remind(self.clock()))   # also when the camera is off
            if not self.bridge.paused:
                await every("alerts", 30, lambda: self.watchers.check(self.clock()))      # "hasn't eaten by 9 am"
            await every("forget", 1800, lambda: self.forget_old(self.clock()))
            if any(s["enabled"] for s in self.sources.settings().values()):
                await every("documents", 900, lambda: asyncio.to_thread(self.sources.sync))
            if self.memory.get_meta("ha_on"):
                await every("ha", 20, lambda: asyncio.to_thread(self.ha.run_once))
            await asyncio.sleep(1)

    # ---------------------------------------------------------------- live updates

    def version(self) -> Dict[str, Any]:
        """A small fingerprint per area. When one changes, the app reloads what shows it."""
        db = self.memory.db
        one = lambda q: tuple(db.execute(q).fetchone())  # noqa: E731
        return {"events": one("SELECT COALESCE(MAX(id), 0), COUNT(*) FROM events"),
                "now": hash(tuple((r["camera_id"], r["facts"]) for r in db.execute("SELECT camera_id, facts FROM state ORDER BY camera_id")))
                ^ hash(tuple((cid, st.problem, self.bridge.looking(cid)) for cid, st in sorted(self.bridge.stats.items()))),
                "agents": hash(tuple(tuple(r) for r in db.execute(
                    "SELECT id, name, access, detail, history_hours, expires_at, paused_at, revoked_at FROM grants")))
                ^ hash(one("SELECT COUNT(*), COALESCE(MAX(id), 0) FROM grant_extras")),
                "receipts": one("SELECT COALESCE(MAX(id), 0) FROM audit"),
                "requests": one("SELECT COUNT(*), COALESCE(SUM(status='open'), 0) FROM access_requests"),
                "alerts": one("SELECT COALESCE(MAX(id), 0) FROM alerts"),
                "questions": one("SELECT COALESCE(SUM(status='open'), 0), COALESCE(MAX(id), 0) FROM questions"),
                "switches": hash((self.bridge.paused, self.policy.door(self.clock())["closed"], self.model["up"]))}


__all__ = ["House", "local_host", "is_https", "LOCAL_CLIENTS", "EVENT_KIND", "HIDDEN_HOME", "floor"]
