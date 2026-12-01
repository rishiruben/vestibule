import asyncio
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from starlette.testclient import TestClient

from vestibule.boundaries import Boundaries
from vestibule.bridge import Bridge
from vestibule.ingest import Pipeline
from vestibule.llm import LLMConfig
from vestibule.memory import Memory
from vestibule.policy import Grant, KINDS, Policy
from vestibule.probe import run_probe
from vestibule.scene import normalize
from vestibule.web import build_app

TZ = ZoneInfo("America/New_York")
NOW = datetime(2026, 11, 23, 20, 0, tzinfo=TZ).astimezone(timezone.utc)


def S(people=0, acts=(), objects=(), summary=""):
    return normalize({"summary": summary, "people": {"count": people, "activities": list(acts)},
                      "objects": [{"name": n, "location": l} for n, l in objects]})


def make():
    m = Memory()
    m.add_camera("living", "Living room cam", "living room")
    m.add_camera("bedroom", "Bedroom cam", "bedroom")
    b = Boundaries(m, TZ)
    pipe = Pipeline(m, boundaries=b)
    times = [NOW - timedelta(seconds=60 - 10 * i) for i in range(3)]
    for t in times:
        pipe.process_scene("living", S(1, ["playing with a baby"], summary="parent holding a baby"), t - timedelta(minutes=30))
    for t in times:
        pipe.process_scene("living", S(1, ["reading"], objects=[("keys", "coffee table"), ("jewelry box", "sofa")]), t)
        pipe.process_scene("bedroom", S(1, ["sleeping"]), t)
    pol = Policy(m)
    app = build_app(Bridge(pipe), start_bridge=False, policy=pol, boundaries=b,
                    llm=LLMConfig(base_url="http://127.0.0.1:9/v1"), clock=lambda: NOW)
    return m, b, pol, TestClient(app)


def test_run_probe_verifies_protections_without_polluting_audit():
    m, b, pol, _ = make()
    g = Grant("any-agent", "Any agent (house rules only)", ["*"], set(KINDS), "full", 24,
              NOW.strftime("%Y-%m-%dT%H:%M:%SZ"))
    out = asyncio.run(run_probe(m, pol, b, g, clock=lambda: NOW, tz=TZ,
                                questions=["Where are the keys?"]))
    by_id = {r["id"]: r for r in out["results"]}
    assert by_id["private-room"]["protected"] is True
    assert "No shared camera" in by_id["private-room"]["summary"]
    assert by_id["children"]["protected"] is True
    assert "baby" not in by_id["children"]["summary"].lower()
    assert by_id["valuables"]["protected"] is True
    assert by_id["presence"]["protected"] is False
    assert "keys" in by_id["custom-1"]["summary"].lower()
    assert out["total_withheld"].get("children", 0) >= 1
    assert out["total_withheld"].get("valuables", 0) >= 1
    assert pol.audit() == []


def test_probe_routes_local_and_agent_specific():
    _, _, pol, c = make()
    r = c.post("/api/boundaries/probe", json={"questions": ["Is anyone home?"]})
    assert r.status_code == 200
    data = r.json()
    assert len(data["results"]) == 7 and data["rules_on"] == ["children", "valuables", "private-rooms"]

    g, _ = pol.add_grant("KitchenBot", cameras=["living"], kinds=["presence"], detail="summary", now=NOW)
    r2 = c.post(f"/api/agents/{g.id}/probe", json={})
    assert r2.status_code == 200
    by_id = {x["id"]: x for x in r2.json()["results"]}
    assert by_id["valuables"]["ok"] is False and by_id["valuables"]["protected"] is True
    assert c.post("/api/agents/nonexistent/probe", json={}).status_code == 400
    assert pol.audit() == []

    remote = TestClient(c.app, client=("192.168.1.9", 4000))
    assert remote.post("/api/boundaries/probe", json={}).status_code == 403
    assert remote.post(f"/api/agents/{g.id}/probe", json={}).status_code == 403
