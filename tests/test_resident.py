import json
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from starlette.testclient import TestClient

from vestibule.boundaries import Boundaries
from vestibule.bridge import Bridge
from vestibule.ingest import Pipeline
from vestibule.llm import LLMConfig
from vestibule.memory import Memory
from vestibule.policy import Policy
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
        pipe.process_scene("living", S(1, ["reading"], objects=[("keys", "coffee table")]), t)
        pipe.process_scene("bedroom", S(1, ["sleeping"]), t)
    pol = Policy(m)
    app = build_app(Bridge(pipe), start_bridge=False, policy=pol, boundaries=b,
                    llm=LLMConfig(base_url="http://127.0.0.1:9/v1"), clock=lambda: NOW)
    return m, b, pol, TestClient(app)


def test_home_and_ask():
    _, _, _, c = make()
    o = c.get("/api/home").json()
    rooms = {r["room"]: r for r in o["rooms"]}
    assert rooms["living room"]["online"] and rooms["living room"]["people"] == 1
    assert rooms["bedroom"]["private"] and not rooms["living room"]["private"] and o["moments"][0]["time"]
    a = c.post("/api/ask", json={"question": "where are my keys?"}).json()
    assert "coffee table" in a["answer"] and a["source"] == "record" and a["chain"] == ["where are my keys?"]
    assert c.post("/api/ask", json={"question": " "}).status_code == 400


def test_house_rules_decide_what_any_agent_hears():
    m, b, pol, c = make()
    data = c.get("/api/boundaries").json()
    assert {r["id"] for r in data["rules"]} >= {"children", "valuables", "private-rooms"}
    assert "children" in data["topics"] and "bedroom" in data["rooms"]

    def probe():
        r = c.post("/api/boundaries/probe", json={}).json()["results"]
        return {x["id"]: x for x in r}
    r = probe()
    told, held = " ".join(r["timeline"]["told"]), " ".join(i["text"] for g in r["timeline"]["held"] for i in g["items"])
    assert "reading" in told and "playing" not in told and "playing" in held
    assert not r["private-room"]["ok"] and "bedroom" not in " ".join(r["presence"]["told"])
    ok = c.put("/api/boundaries/empty-home", json={"kind": "empty_home", "scope": "share", "enabled": True, "params": {}})
    assert ok.status_code == 200 and ok.json()["guarantee"] == "hard"
    assert "reading" not in json.dumps(probe()["presence"]["told"]) and "arrived" not in " ".join(probe()["timeline"]["told"])
    bad = c.put("/api/boundaries/x", json={"kind": "quiet_hours", "scope": "share", "params": {"start": "9pm"}})
    assert bad.status_code == 400 and "quiet hours" in bad.json()["error"]
    assert c.delete("/api/boundaries/empty-home").json() == {"deleted": True}
    assert len(c.post("/api/boundaries/reset").json()["rules"]) == 6

    allow = c.put("/api/boundaries/living-only-keys", json={
        "kind": "allowlist", "scope": "share", "enabled": True,
        "params": {"rooms": ["living room"], "kinds": ["objects"], "subjects": ["keys"]},
    })
    assert allow.status_code == 200 and allow.json()["guarantee"] == "hard"
    t = probe()["timeline"]
    assert "keys" in " ".join(t["told"]) and "reading" not in " ".join(t["told"]) and "reading" in json.dumps(t["held"])


def test_agents_cameras_and_local_only():
    m, b, pol, c = make()
    r = c.post("/api/agents", json={"name": "Hermes", "cameras": ["living"], "kinds": ["presence", "objects"],
                                    "detail": "summary", "history_hours": 24}).json()
    assert r["token"].startswith("vst_") and "Authorization" in str(r["config"]) and "claude mcp add" in r["claude_code"]
    agents = c.get("/api/agents").json()["agents"]
    assert agents[0]["name"] == "Hermes" and agents[0]["access"]["rooms"] == ["living room"]
    assert c.post("/api/agents/hermes/revoke").json() == {"revoked": True}
    assert c.get("/api/receipts").json()["receipts"] == []
    cams = c.get("/api/cameras").json()["cameras"]
    assert {x["camera"] for x in cams} == {"living", "bedroom"} and all("online" in x for x in cams)
    assert c.post("/api/cameras", json={"id": "Porch Cam", "name": "Porch", "room": "Porch"}).json() == {"id": "porch-cam"}
    link = c.post("/api/cameras/porch-cam/pair").json()["link"]
    assert "/cam#cam=porch-cam&token=cam_" in link
    assert c.post("/api/cameras/porch-cam/disable").json()["enabled"] is False
    assert c.get("/").status_code == 200
    remote = TestClient(c.app, client=("192.168.1.9", 4000))
    assert remote.get("/").status_code == 403 and remote.get("/api/home").status_code == 403
    assert remote.get("/api/boundaries").status_code == 403
