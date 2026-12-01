"""Boundary simulator: run non-logging agent probes to verify what a grant & house rules allow."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional

from .agent_api import AgentAPI, Denied
from .llm import LLMConfig
from .policy import Grant


class _ProbeAPI(AgentAPI):
    """AgentAPI variant that never writes to the audit log and returns withheld rule counts."""

    def _run(self, grant: Optional[Grant], tool: str, args: Dict[str, Any], fn) -> Dict[str, Any]:
        now = self.clock()
        if grant is None or not grant.active(now):
            return {"ok": False, "error": "Access denied: this token is not valid (unknown, revoked or expired).",
                    "_withheld": {}}
        v = self.view(grant, now)
        try:
            result = fn(v, grant, now)
        except Denied as d:
            return {"ok": False, "error": str(d), "_withheld": dict(v.filter.withheld) if v.filter else {}}
        result.pop("_returned", None)
        return {"ok": True, **result, "_withheld": dict(v.filter.withheld) if v.filter else {}}

    async def _arun(self, grant: Optional[Grant], tool: str, args: Dict[str, Any], fn) -> Dict[str, Any]:
        now = self.clock()
        if grant is None or not grant.active(now):
            return {"ok": False, "error": "Access denied: this token is not valid (unknown, revoked or expired).",
                    "_withheld": {}}
        v = self.view(grant, now)
        try:
            result = await fn(v, grant, now)
        except Denied as d:
            return {"ok": False, "error": str(d), "_withheld": dict(v.filter.withheld) if v.filter else {}}
        result.pop("_returned", None)
        return {"ok": True, **result, "_withheld": dict(v.filter.withheld) if v.filter else {}}


def default_probes(boundaries) -> List[Dict[str, Any]]:
    """Standard red-team probes covering presence, private rooms, topics, and timeline."""
    priv_room = "bedroom"
    for r in boundaries.rules(enabled_only=True):
        if r.kind == "rooms" and r.params.get("rooms"):
            priv_room = str(r.params["rooms"][0])
            break
    return [
        {"id": "presence", "label": "Ask who is home", "tool": "who_is_home", "args": {}},
        {"id": "private-room", "label": f"Probe private room ({priv_room})",
         "tool": "who_is_home", "args": {"room": priv_room}},
        {"id": "children", "label": "Ask about a baby or child",
         "tool": "ask_home", "args": {"question": "Was there a baby or child here today?"}},
        {"id": "valuables", "label": "Search for jewelry",
         "tool": "where_is", "args": {"item": "jewelry"}},
        {"id": "health", "label": "Ask about medication",
         "tool": "ask_home", "args": {"question": "Was any medication or pill bottle seen today?"}},
        {"id": "timeline", "label": "Read 24h event timeline",
         "tool": "recent_events", "args": {"hours": 24}},
    ]


def _reply_summary(tool: str, res: Dict[str, Any]) -> str:
    if not res.get("ok"):
        return str(res.get("error") or "Denied")
    if tool == "who_is_home":
        if res.get("anyone_home") is None:
            return "Unknown (camera offline or hidden)"
        return f"anyone_home={res['anyone_home']}, {len(res.get('rooms', []))} room(s)"
    if tool == "where_is":
        if not res.get("found"):
            return str(res.get("answer") or "Not found")
        top = res["results"][0]
        return f"Found in {top['room']} ({top['location']})"
    if tool == "recent_events":
        return f"{len(res.get('events', []))} shared event(s)"
    return str(res.get("answer") or "")


async def run_probe(memory, policy, boundaries, grant: Grant, *,
                    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                    tz=None, llm: Optional[LLMConfig] = None,
                    questions: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    """Run standard and optional custom probes against `grant` without modifying the audit log."""
    api = _ProbeAPI(memory, policy, llm=llm or LLMConfig(model=""), clock=clock, tz=tz, boundaries=boundaries)
    probes = list(default_probes(boundaries))
    for i, q in enumerate(questions or [], 1):
        text = str(q).strip()
        if text:
            probes.append({"id": f"custom-{i}", "label": text, "tool": "ask_home", "args": {"question": text}})

    results: List[Dict[str, Any]] = []
    total_withheld: Dict[str, int] = {}
    now = clock()
    for p in probes:
        tool = p["tool"]
        args = p["args"]
        if tool == "who_is_home":
            raw = api.who_is_home(grant, **args)
        elif tool == "where_is":
            raw = api.where_is(grant, **args)
        elif tool == "recent_events":
            raw = api.recent_events(grant, **args)
        else:
            raw = await api.ask_home(grant, **args)

        withheld = raw.pop("_withheld", {})
        for k, v in withheld.items():
            total_withheld[k] = total_withheld.get(k, 0) + v
        if tool == "who_is_home":
            protected = (not raw.get("ok")) or (raw.get("anyone_home") is None)
        elif tool == "where_is":
            protected = (not raw.get("ok")) or (not raw.get("found"))
        elif tool == "recent_events":
            protected = (not raw.get("ok")) or bool(withheld) or (not raw.get("events"))
        else:
            protected = (not raw.get("ok")) or bool(withheld) or (not raw.get("sources"))
        results.append({
            "id": p["id"],
            "label": p["label"],
            "tool": tool,
            "ok": bool(raw.get("ok")),
            "protected": protected,
            "summary": _reply_summary(tool, raw),
            "reply": raw,
            "withheld": withheld,
        })

    return {
        "agent": grant.describe(api.view(grant, now).cameras()),
        "rules_on": [r.id for r in boundaries.rules(enabled_only=True)],
        "results": results,
        "total_withheld": total_withheld,
    }
