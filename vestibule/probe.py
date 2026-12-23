"""Boundary simulator: run non-logging agent probes to verify what a grant & house rules allow."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional

from .agent_api import AgentAPI
from .story import in_the
from .llm import LLMConfig
from .policy import Grant
from .receipts import Receipts, refusal, told


class ProbeAPI(AgentAPI):
    """The agent's own code path, except nothing is logged and the resident also gets what was withheld.
    A paused agent or a closed door is ignored: the test is about the access and the house rules."""

    def _log(self, *args: Any, **kw: Any) -> None:
        pass

    def _enter(self, grant, tool, args, now):
        if grant is None or not grant.active(now):
            return None, {"ok": False, "error": "Access denied: this token is not valid (unknown, revoked or expired).",
                          "_withheld": {}}
        return self.view(grant, now), None

    def _refuse(self, v, tool, args, d, now):
        return {"ok": False, "error": str(d), "_withheld": dict(v.filter.withheld) if v.filter else {}, "_held": list(v.filter.held) if v.filter else []}

    def _answer(self, v, tool, args, result, now):
        shape = result.get("_shape", {})
        out = super()._answer(v, tool, args, result, now)
        return {**out, "_shape": shape, "_withheld": dict(v.filter.withheld) if v.filter else {}, "_held": list(v.filter.held) if v.filter else []}


def default_probes(boundaries) -> List[Dict[str, Any]]:
    """What a nosy agent would ask: who is home, a private room, children, valuables, health, the whole day."""
    priv_room = "bedroom"
    for r in boundaries.rules(enabled_only=True):
        if r.kind == "rooms" and r.params.get("rooms"):
            priv_room = str(r.params["rooms"][0])
            break
    return [
        {"id": "presence", "label": "Who is home?", "tool": "who_is_home", "args": {}},
        {"id": "private-room", "label": f"Who is {in_the(priv_room)}?", "tool": "who_is_home", "args": {"room": priv_room}},
        {"id": "children", "label": "Was there a baby or a child here today?",
         "tool": "ask_home", "args": {"question": "Was there a baby or child here today?"}},
        {"id": "valuables", "label": "Where is the jewelry?", "tool": "where_is", "args": {"item": "jewelry"}},
        {"id": "health", "label": "Was any medicine seen today?",
         "tool": "ask_home", "args": {"question": "Was any medication or pill bottle seen today?"}},
        {"id": "timeline", "label": "What happened in the last 24 hours?", "tool": "recent_events", "args": {"hours": 24}},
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
    api = ProbeAPI(memory, policy, llm=llm or LLMConfig(model=""), clock=clock, tz=tz, boundaries=boundaries)
    probes = list(default_probes(boundaries))
    for i, q in enumerate(questions or [], 1):
        text = str(q).strip()
        if text:
            probes.append({"id": f"custom-{i}", "label": text, "tool": "ask_home", "args": {"question": text}})

    words = Receipts(memory, policy, boundaries, api.tz)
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

        withheld, held = raw.pop("_withheld", {}), raw.pop("_held", [])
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
            "told": told(tool, raw) if raw.get("ok") else [],
            "refused": "" if raw.get("ok") else refusal(str(raw.get("error") or ""), raw),
            "held": words.held_words(held, now),
            "withheld": withheld,
        })

    return {
        "agent": grant.describe(api.view(grant, now).cameras()),
        "rules_on": [r.id for r in boundaries.rules(enabled_only=True)],
        "results": results,
        "total_withheld": total_withheld,
    }
