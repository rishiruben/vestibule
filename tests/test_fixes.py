"""Bugs found by using the app as a new and a daily resident, kept fixed."""
import asyncio
import io
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from PIL import Image
from starlette.testclient import TestClient

from vestibule.agent_api import AgentAPI
from vestibule.audio import AudioEvent, AudioIngest
from vestibule.boundaries import Boundaries, Rule
from vestibule.bridge import Bridge
from vestibule.changes import Change
from vestibule.household import Household
from vestibule.ingest import Pipeline
from vestibule.memory import Memory
from vestibule.policy import Policy
from vestibule.scene import normalize
from vestibule.watchers import Watcher, Watchers
from vestibule.web import build_app

NOW = datetime(2026, 12, 20, 15, 0, tzinfo=timezone.utc)


@pytest.fixture
def home():
    m = Memory()
    m.add_camera("living", "Living room cam", "living room")
    m.add_camera("porch", "Porch cam", "porch")
    return m


def client(m, b, pol=None, pipe=None, **kw):
    pipe = pipe or Pipeline(m, boundaries=b)
    return TestClient(build_app(Bridge(pipe, clock=lambda: NOW), start_bridge=False, policy=pol or Policy(m),
                                boundaries=b, clock=lambda: NOW), **kw)


def jpeg(color="white"):
    b = io.BytesIO()
    Image.new("RGB", (320, 240), color).save(b, "JPEG")
    return b.getvalue()


def test_an_agent_cannot_break_the_activity_log_with_a_long_request(home):
    b, pol = Boundaries(home), Policy(home)
    g, _ = pol.add_grant("Chatty", kinds=["presence", "objects"], now=NOW)
    api = AgentAPI(home, pol, boundaries=b, clock=lambda: NOW)
    api.where_is(g, "x" * 5000)
    asyncio.run(api.ask_home(g, "where " * 5000))
    rows = pol.audit()
    assert len(rows) == 2 and all(len(str(r["args"])) < 500 for r in rows)
    # rows cut in half by older versions are still readable
    home.db.execute("UPDATE audit SET args = '{\"item\": \"xxx' WHERE id = 1")
    assert "unreadable" in pol.audit()[-1]["args"]
    c = client(home, b, pol)
    assert [c.get(p).status_code for p in ("/api/agents", "/api/receipts", "/api/home")] == [200, 200, 200]


def test_other_websites_cannot_change_anything(home):
    b = Boundaries(home)
    b.save(Rule("no-porch", "rooms", "record", True, {"rooms": ["porch"]}))
    c = client(home, b)
    kept = lambda: any(r.id == "no-porch" for r in b.rules())  # noqa: E731
    for headers in ({"origin": "https://evil.example"}, {"sec-fetch-site": "cross-site"}, {"origin": "null"},
                    {"origin": "http://localhost:3000", "sec-fetch-site": "same-site"}):
        r = c.post("/api/boundaries/reset", content="x", headers={"content-type": "text/plain", **headers})
        assert r.status_code == 403 and kept()
    assert c.post("/api/boundaries/reset", headers={"origin": "http://testserver", "sec-fetch-site": "same-origin"}).status_code == 200
    assert not kept()


def test_stop_watching_survives_a_restart_and_can_end_by_itself(tmp_path):
    clock = {"now": NOW}

    def start():
        m = Memory(tmp_path / "v.db")
        m.add_camera("porch", "Porch cam", "porch")
        return Bridge(Pipeline(m, boundaries=Boundaries(m)), clock=lambda: clock["now"])

    b = start()
    b.pause()
    assert start().paused                       # it used to start watching again after a restart
    b.resume()
    assert not start().paused
    b.pause(until=NOW + timedelta(hours=1))
    b2 = start()
    assert b2.paused and b2.status()["paused_until"] == "2026-12-20T16:00:00Z"
    clock["now"] = NOW + timedelta(minutes=61)
    assert not b2.paused and b2.status()["paused_until"] is None and not start().paused


class Closeups:
    places = strong_prob = None

    def __init__(self):
        self.questions = []

    def see(self, *a, **k):
        pass

    async def observe(self, cam, image, scene, ts):
        return [Change("object_appeared", "package", "front step", after="front step")]


def test_item_alerts_work_with_closeups_on(home):
    b, ws = Boundaries(home), Watchers(home)
    ws.save(Watcher("parcels", "Parcels", "item_appeared", True, {"subjects": ["package"]}, 300.0, ""))
    pipe = Pipeline(home, boundaries=b, household=Household(home), watchers=ws, closeups=Closeups())

    async def go():
        for i in range(3):
            ts = NOW + timedelta(seconds=30 * i)
            pipe.closeup_tick("porch", b"", normalize({"people": 0}), ts)
            await pipe.drain_closeups()
    asyncio.run(go())
    assert [a["text"] for a in ws.alerts()] == ["Parcels: The package turned up on the front step, on the porch"]


def test_every_alert_reaches_its_webhook_and_a_failed_one_is_tried_again(home):
    b = Boundaries(home)
    ws = Watchers(home, boundaries=b)
    hook = "http://127.0.0.1:9999/hook"
    ws.save(Watcher("someone", "Someone", "room_activity", True, {}, 0.0, hook))
    ws.save(Watcher("parcels", "Parcels", "item_appeared", True, {}, 0.0, hook))
    sent, up = [], {"ok": False}

    def handler(req):
        sent.append(req.read().decode())
        return httpx.Response(200 if up["ok"] else 500)

    pipe = Pipeline(home, boundaries=b, household=Household(home), watchers=ws)

    async def analyze(cid, data, ts):
        return pipe.process_scene(cid, normalize({"people": 1}), ts)

    br = Bridge(pipe, analyze=analyze, clock=lambda: NOW, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    br.submit("porch", jpeg(), NOW)
    asyncio.run(br.process_next())
    br.submit("porch", jpeg(), NOW)                 # nothing moved: no model call, but this frame confirms the arrival
    assert [a["text"] for a in ws.alerts()] == ["Someone: 1 person on the porch"]
    assert asyncio.run(br.deliver_alerts()) == 0 and len(sent) == 1
    up["ok"] = True
    assert asyncio.run(br.deliver_alerts()) == 1 and asyncio.run(br.deliver_alerts()) == 0
    # what a house rule covers never goes out, and isn't tried over and over
    ws.evaluate("porch", [Change("object_appeared", "jewelry box", "bench")], NOW)
    assert asyncio.run(br.deliver_alerts()) == 0 and ws.pending(NOW) == [] and "jewelry" not in " ".join(sent)
    # sounds raise alerts outside the bridge; they go through the same door
    ws.save(Watcher("sensor", "Door", "sensor_change", True, {}, 0.0, hook))
    ws.evaluate("porch", [Change("sensor_changed", "front door", "on", after="front door opened")], NOW)
    assert asyncio.run(br.deliver_alerts()) == 1 and "front door opened" in sent[-1].lower()


def test_request_counts_are_not_capped(home):
    b, pol = Boundaries(home), Policy(home)
    g, _ = pol.add_grant("Busy", now=NOW)
    for i in range(1100):
        pol.log(g.id, "who_is_home", {}, "denied" if i % 10 == 0 else "allowed",
                "withheld by house rules: children×1" if i % 10 == 1 else "", now=NOW)
    c = client(home, b, pol)
    a = c.get("/api/agents").json()["agents"][0]
    assert a["calls"] == 1100 and a["denied"] == 110
    assert c.get("/api/home").json()["agents"][0]["today"] == {"asked": 1100, "refused": 110, "held": 110}


def test_changing_a_rule_keeps_its_place_in_the_list(home):
    b = Boundaries(home)
    before = [r.id for r in b.rules()]
    first = b.rules()[0]
    first.enabled = not first.enabled
    b.save(first)
    assert [r.id for r in b.rules()] == before and b.rules()[0].enabled == first.enabled


def test_a_rule_for_a_room_matches_however_the_camera_wrote_it():
    m = Memory()
    m.add_camera("bed", "Bed cam", "Bedroom")      # typed with a capital on the command line
    b, pol = Boundaries(m), Policy(m)
    g, _ = pol.add_grant("Hermes", kinds=["presence"], now=NOW)
    api = AgentAPI(m, pol, boundaries=b, clock=lambda: NOW)
    assert b._camera_blocked("bed", "share") == "private-rooms" and api.what_can_i_see(g)["access"]["rooms"] == []


def test_nobody_home_says_which_rooms_it_covers(home):
    b, pol = Boundaries(home), Policy(home)
    pipe = Pipeline(home, boundaries=b)
    for i in range(2):
        pipe.process_scene("living", normalize({"people": 0}), NOW - timedelta(seconds=30 - i))
        pipe.process_scene("porch", normalize({"people": 1}), NOW - timedelta(seconds=30 - i))
    api = AgentAPI(home, pol, boundaries=b, clock=lambda: NOW)
    g, _ = pol.add_grant("Hermes", cameras=["living"], kinds=["presence"], now=NOW)
    r = api.who_is_home(g)
    assert r["anyone_home"] is False and "rooms shared with you" in r["covers"] and "porch" not in str(r)
    g2, _ = pol.add_grant("All", kinds=["presence"], now=NOW)
    assert "covers" not in api.who_is_home(g2)
