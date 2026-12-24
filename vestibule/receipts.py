"""Receipts: what each agent asked, exactly what it was told, and what was held back, in plain words.

The log (policy.py) keeps every reply as it was sent. This module only puts it into sentences, for
the resident. What was held back is shown here and nowhere else: an agent is never told that
something was withheld.
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional

from .ask import local_when
from .memory import Memory, parse_iso, utc_iso
from .policy import Policy, _loads
from .story import in_the, many, say, spot


def _span(hours: Any) -> str:
    try:
        h = float(hours)
    except (TypeError, ValueError):
        return "a while"
    if h < 1:
        return f"{round(h * 60)} minutes"
    return f"{round(h / 24)} days" if h >= 48 else "hour" if h == 1 else f"{h:g} hours"


def asked(tool: str, args: Dict[str, Any]) -> str:
    """The request as a question a person would ask."""
    a = args or {}
    room = str(a.get("room") or "").strip()
    day = a.get("date") or ""
    if tool == "ask_home":
        return str(a.get("question") or "").strip() or "A question about the home"
    if tool == "who_is_home":
        return f"Is anyone {in_the(room)}?" if room else "Is anyone home?"
    if tool == "recent_events":
        return f"What happened in the last {_span(a.get('hours', 6))}{f' {in_the(room)}' if room else ''}?"
    if tool == "request_access":
        from .door import KIND_WORDS, join_words
        kinds = [k for k in ([a["kinds"]] if isinstance(a.get("kinds"), str) else a.get("kinds") or []) if k in KIND_WORDS]
        rooms = [a["rooms"]] if isinstance(a.get("rooms"), str) else [str(r) for r in a.get("rooms") or []]
        what = join_words([KIND_WORDS[k] for k in kinds]) or "more detail"
        return f"May I know {what}{' in the ' + join_words(rooms) if rooms else ''}?"
    return {
        "connected": "Connected for the first time since Vestibule started",
        "what_can_i_see": "What am I allowed to see?",
        "where_is": _where(str(a.get("item") or "").strip()),
        "pets_status": "What are the pets doing?",
        "plants_status": "How are the plants?",
        "workout_summary": f"What workouts were done {'on ' + day if day else 'today'}?",
        "daily_recap": f"How was {'the day on ' + day if day else 'today'}?",
        "routine_status": "Is anything different from the usual routine?",
        "recent_alerts": f"Any alerts in the last {_span(a.get('hours', 24))}?",
        "search_documents": f"Search {a.get('source') or 'documents'} for: {a.get('query') or ''}",
        "read_document": "Read a document",
        "picture": f"A picture of the {room or 'room'}",
        "access_request": "Did you answer my request?",
        "home_assistant": "Sent to Home Assistant",
    }.get(tool, tool.replace("_", " ").capitalize())


def _where(item: str) -> str:
    """"Where are the keys?" An agent may have asked for "my keys" or "Sam's phone", which needs no "the"."""
    thing = re.sub(r"^(?:the|an?|my)\s+", "", item, flags=re.I) or "something"
    whose = re.match(r"(?:your|our|his|her|their)\b|\S+[’']s?\s", thing, re.I) or thing == "something"
    return f"Where {'are' if many(thing.lower()) else 'is'} {'' if whose else 'the '}{thing}?"


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:]


def _line(e: Dict[str, Any]) -> str:
    """"5:48 pm, living room: 1 person arrived"."""
    return _cap(f"{str(e['time']).removeprefix('today at ')}, {e['room']}: {e['what']}")


def _people(n: int, room: str, acts: List[str]) -> str:
    who = "Nobody" if not n else "1 person" if n == 1 else f"{n} people"
    return f"{who} {in_the(room)}" + (f", {', '.join(say(x) for x in acts)}" if acts else "")


def told(tool: str, r: Optional[Dict[str, Any]]) -> List[str]:
    """The reply, line by line. Every line comes from what was sent."""
    if not isinstance(r, dict):
        return []
    if tool == "what_can_i_see":
        a = r.get("access") or {}
        return [f"Its own access: {', '.join(a.get('kinds') or ['nothing'])} in {', '.join(a.get('rooms') or ['no room'])}"]
    if tool == "who_is_home":
        if "rooms" not in r:
            return [{True: "Someone is home", False: "Nobody is in view"}.get(r.get("anyone_home"), "It can't tell right now")]
        out = [f"The {x['room']} camera is off or offline" if x.get("camera_offline")
               else _people(x.get("people", 0), x["room"], x.get("activities") or []) for x in r["rooms"]]
        return out or ["It can't tell right now"]
    if tool == "where_is":
        if not r.get("found"):
            return [str(r.get("answer") or "Not seen")]
        return [f"{_cap(h['item'])}: {', '.join(filter(None, (spot(h['location'] or ''), in_the(h['room']))))}"
                + (" (in view now)" if h.get("visible_now") else f" ({h['since']})" if h.get("since") else "") for h in r.get("results", [])]
    if tool == "pets_status":
        if "pets_in_view" in r:
            return [f"In view: {', '.join(r['pets_in_view'])}" if r["pets_in_view"] else "No pets in view"]
        now = [f"{_cap(p['pet'])} is {in_the(p['room'])} now" + (f", {p['doing']}" if p.get("doing") else "") for p in r.get("now", [])]
        return (now + [_line(e) for e in r.get("last_12h", [])]) or ["Nothing about the pets"]
    if tool == "plants_status":
        if isinstance(r.get("plants"), int):
            return [f"{r['plants']} plants, {r.get('need_water', 0)} need water"]
        rows = [f"{p['plant']} ({p['room']}): {'needs water, ' + str(p.get('why') or '') if p.get('needs_water') else 'doesn’t need water'}; "
                f"leaves {p.get('leaves')}" for p in r.get("plants", [])]
        return rows or ["No plants shared"]
    if tool in ("recent_events", "recent_alerts"):
        rows = r.get("events") if tool == "recent_events" else r.get("alerts")
        return [_line(e) for e in rows or []] or ["Nothing"]
    if tool == "ask_home":
        return [re.sub(r"\s*\[[A-Z]\d+(?:\s*,\s*[A-Z]\d+)*\]", "", str(r.get("answer") or ""))] + [str(x) for x in r.get("sources") or []]
    if tool == "daily_recap":
        return [re.sub(r"\s*\[[A-Z]\d+(?:\s*,\s*[A-Z]\d+)*\]", "", str(r.get("recap") or ""))]
    if tool == "routine_status":
        return [str(n) for n in r.get("notes") or []] or ["Nothing unusual"]
    if tool == "workout_summary":
        return [f"{s['time']}: {s['reps']} {s['exercise']}" for s in r.get("sets", [])] or ["No workouts"]
    if tool == "search_documents":
        return [f"{d.get('title') or 'Untitled'} ({d.get('source') or 'document'}, {d.get('date') or ''})" for d in r.get("documents", [])] or ["No documents"]
    if tool == "read_document":
        d = r.get("document")
        return [str(d.get("title") or "Untitled"), str(d.get("text") or "")[:600]] if d else ["No such document"]
    if tool == "picture":
        p = r.get("picture")
        if not p:
            return [str(r.get("message") or "No picture")]
        b = p.get("blurred") or {}
        n = max(b.get("people", 0), b.get("faces", 0))
        return [f"A picture of the {p['room']} from {p['as_of']}, " + ("with nobody in it" if not n else f"with {n} {'person' if n == 1 else 'people'} blurred")]
    if tool in ("request_access", "access_request"):
        return [str(r.get("message") or "")]
    if tool == "home_assistant":
        return [str(x) for x in r.get("sent") or []]
    return [json.dumps(r)[:400]] if r else []


def refusal(reason: str, reply: Optional[Dict[str, Any]]) -> str:
    """Why it got nothing, from the resident's side."""
    reason = reason or ""
    fixed = {"no active grant": "Its access has ended", "this agent is paused": "You paused it", "the door is closed": "You had closed the door"}
    if reason in fixed:
        return fixed[reason]
    m = re.match(r"Not shared with you: (.+?)(?: \((?:needs|a house rule).*?\))?\. ?", reason + " ")
    if m:
        return f"You don’t share this with it: {m.group(1)}"
    m = re.match(r"No shared camera covers '(.+?)'", reason)
    if m:
        return f"You don’t share the {m.group(1)} with it, or no camera covers it"
    return (reason.split(" You can ask")[0] or str((reply or {}).get("error") or "Refused")).rstrip(".")


class Receipts:
    def __init__(self, memory: Memory, policy: Policy, boundaries, tz):
        self.memory, self.policy, self.boundaries, self.tz = memory, policy, boundaries, tz

    def held_words(self, held: List[Dict[str, Any]], now) -> List[Dict[str, Any]]:
        labels = {r.id: r.label() for r in self.boundaries.rules()}
        rooms = {c.id: c.room for c in self.memory.cameras()}
        ids = [h["event"] for h in held if h.get("event")]
        evs = {e["id"]: dict(e) for e in self.memory.db.execute(
            f"SELECT e.*, c.room AS room FROM events e JOIN cameras c ON c.id=e.camera_id WHERE e.id IN ({','.join('?' * len(ids))})", ids)} if ids else {}
        alert_ids = [h["alert"] for h in held if h.get("alert")]
        alerts = {a["id"]: dict(a) for a in self.memory.db.execute(
            f"SELECT * FROM alerts WHERE id IN ({','.join('?' * len(alert_ids))})", alert_ids)} if alert_ids else {}
        groups: Dict[str, Dict[str, Any]] = {}
        for h in held:
            g = groups.setdefault(h["rule"], {"rule": h["rule"], "label": labels.get(h["rule"], "A rule you’ve since removed"), "items": []})
            if h.get("event"):
                e = evs.get(h["event"])
                item = {"text": _cap(e["text"]), "room": e["room"], "when": local_when(e["ts"], self.tz, now)} if e else {"text": "Something you’ve since deleted"}
            elif h.get("alert"):
                a = alerts.get(h["alert"])
                item = {"text": a["text"], "room": a["room"], "when": local_when(a["ts"], self.tz, now)} if a else {"text": "An alert you’ve since deleted"}
            else:
                what = {"people": "Who was there", "activity": f"Someone {h.get('what', '')}", "pet": _cap(str(h.get("what", "a pet"))),
                        "object": _cap(str(h.get("what", "an item")))}.get(h.get("part", ""), "Everything there")
                item = {"text": what, "room": rooms.get(h.get("now", ""), ""), "when": "at that moment"}
            if item not in g["items"]:
                g["items"].append(item)
        return list(groups.values())

    def one(self, row: Dict[str, Any], names: Dict[str, str], now) -> Dict[str, Any]:
        ok = row["decision"] == "allowed"
        note = row["reason"] or ""
        held = self.held_words(row["held"], now)
        if not held and note.startswith("withheld by house rules: "):      # written before replies were kept
            labels = {r.id: r.label() for r in self.boundaries.rules()}
            held = [{"rule": rid, "label": labels.get(rid, rid), "items": [{"text": f"{n} thing{'' if n == '1' else 's'}"}]}
                    for rid, n in re.findall(r"([a-z0-9-]+)×(\d+)", note)]
        extra = re.sub(r"^withheld by house rules: [^;]*;? ?", "", note) if ok else ""
        r = row["reply"]
        return {"id": row["id"], "ts": row["ts"], "when": local_when(row["ts"], self.tz, now), "agent": row["agent_id"],
                "name": names.get(row["agent_id"], "Unknown" if row["agent_id"] == "unknown" else row["agent_id"]),
                "tool": row["tool"], "asked": asked(row["tool"], row["args"]), "ok": ok,
                "told": told(row["tool"], r) if ok else [], "refused": "" if ok else refusal(note, r),
                "held": held, "note": extra, "frame": (r or {}).get("_frame") if isinstance(r, dict) else None,
                "shortened": bool((r or {}).get("_shortened")) if isinstance(r, dict) else False,
                "kept": r is not None or not ok, "reply": {k: v for k, v in r.items() if not k.startswith("_")} if isinstance(r, dict) else None}

    def list(self, now, agent: Optional[str] = None, limit: int = 40, before_id: Optional[int] = None) -> Dict[str, Any]:
        """Newest first. The same question with the same answer, asked again and again, is one line."""
        names = {g.id: g.name for g in self.policy.grants()}
        rows = self.policy.audit(agent, limit=limit * 5, before_id=before_id)
        out: List[Dict[str, Any]] = []
        last = None
        for i, row in enumerate(rows):
            key = (row["agent_id"], row["tool"], json.dumps(row["args"], sort_keys=True), row["decision"],
                   json.dumps(_timeless(row["reply"]), sort_keys=True), json.dumps(row["held"], sort_keys=True))
            if out and key == last:
                out[-1]["times"] += 1
                out[-1]["since"] = local_when(row["ts"], self.tz, now)
                continue
            if len(out) == limit:
                return {"receipts": out, "more": rows[i - 1]["id"]}
            last = key
            out.append({**self.one(row, names, now), "times": 1, "since": None})
        return {"receipts": out, "more": rows[-1]["id"] if len(rows) == limit * 5 else None}


    def on(self, start, end, agent: Optional[str] = None) -> List[Dict[str, Any]]:
        """Who asked what between two moments, oldest first, for the day on the floor plan. Only the questions."""
        names = {g.id: g.name for g in self.policy.grants()}
        rows = self.policy.db.execute(
            "SELECT id, ts, agent_id, tool, args, decision FROM audit WHERE ts>=? AND ts<? AND tool NOT IN ('connected', 'home_assistant', 'access_request')"
            + (" AND agent_id=?" if agent else "") + " ORDER BY id DESC LIMIT 400", (utc_iso(start), utc_iso(end), *([agent] if agent else []))).fetchall()
        return [{"id": r["id"], "ts": r["ts"], "agent": r["agent_id"], "name": names[r["agent_id"]], "asked": asked(r["tool"], _loads(r["args"], {})), "ok": r["decision"] == "allowed"}
                for r in reversed(rows) if r["agent_id"] in names]


def _timeless(reply: Any) -> Any:
    """A reply without its "as of" times, to see whether the answer itself changed."""
    if isinstance(reply, dict):
        return {k: _timeless(v) for k, v in reply.items() if k != "as_of"}
    return [_timeless(x) for x in reply] if isinstance(reply, list) else reply


def today_told(policy: Policy, day0) -> Dict[str, int]:
    """How many times each agent was told something since midnight."""
    return {a: c["calls"] - c["denied"] for a, c in policy.counts(day0).items()}


__all__ = ["Receipts", "asked", "told", "refusal", "today_told", "parse_iso"]
