import asyncio
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx
import pytest
from starlette.testclient import TestClient

from vestibule.agent_api import AgentAPI
from vestibule.boundaries import Boundaries, Rule
from vestibule.bridge import Bridge
from vestibule.household import Household
from vestibule.ingest import Pipeline
from vestibule.memory import Memory
from vestibule.policy import Policy
from vestibule.scene import normalize
from vestibule.watchers import Watcher, Watchers
from vestibule.web import build_app

TZ = ZoneInfo("America/New_York")
NOW = datetime(2026, 11, 26, 20, 0, tzinfo=TZ).astimezone(timezone.utc)


def S(people=0, acts=(), pets=(), objects=(), summary=""):
    return normalize({"summary": summary, "people": {"count": people, "activities": list(acts)},
                      "pets": [{"kind": k, "activity": a} for k, a in pets],
                      "objects": [{"name": n, "location": l} for n, l in objects]})


def feed(pipe, cam, scene, start, n=3):
    outs = []
    for i in range(n):
        outs.append(pipe.process_scene(cam, scene, start + timedelta(seconds=10 * i)))
    return outs


def test_watcher_validation_refuses_public_webhook():
    m = Memory()
    ws = Watchers(m)
    with pytest.raises(ValueError):
        ws.save(Watcher("pub", "Bad", "item_appeared", webhook_url="https://example.com/hook"))
    with pytest.raises(ValueError):
        ws.save(Watcher("bad-win", "Bad", "room_activity", params={"start": "25:00", "end": "06:00"}))


def test_watchers_evaluate_cooldown_watch_items_and_boundaries():
    m = Memory()
    m.add_camera("porch", "Porch cam", "porch")
    m.add_camera("living", "Living cam", "living room")
    b = Boundaries(m, TZ)
    hh = Household(m)
    hh.save_profile({"watch": ["package"]})
    ws = Watchers(m, boundaries=b)
    pipe = Pipeline(m, boundaries=b, household=hh, watchers=ws)
    pol = Policy(m)
    api = AgentAPI(m, pol, clock=lambda: NOW, tz=TZ, boundaries=b)

    ws.save(Watcher("pkg", "Package alert", "any_watch_item", params={"rooms": ["porch"]}, cooldown_s=300))
    ws.save(Watcher("night-living", "Night living", "room_activity",
                    params={"rooms": ["living room"], "start": "19:00", "end": "07:00"}, cooldown_s=60))

    # 1. Package appears on porch -> triggers alert
    outs = feed(pipe, "porch", S(objects=[("package", "step")]), NOW - timedelta(minutes=20))
    assert sum(len(o.alerts) for o in outs) == 1

    # 2. Second package sighting within 300s cooldown -> suppressed
    feed(pipe, "porch", S(), NOW - timedelta(minutes=18), 6)
    outs2 = feed(pipe, "porch", S(objects=[("package", "mat")]), NOW - timedelta(minutes=17))
    assert sum(len(o.alerts) for o in outs2) == 0

    # 3. Baby moment in living room during night window -> alert created locally if share-only,
    #    but completely withheld from AgentAPI.recent_alerts()!
    feed(pipe, "living", S(1, ["playing with a baby"], summary="holding a baby"), NOW - timedelta(minutes=10))
    feed(pipe, "living", S(), NOW - timedelta(minutes=8), 4)
    feed(pipe, "living", S(1, ["reading"]), NOW - timedelta(minutes=1))

    g, _ = pol.add_grant("Hermes", kinds=["presence", "activities", "objects"], detail="summary",
                         history_hours=24, now=NOW)
    agent_alerts = api.recent_alerts(g, hours=24)
    assert agent_alerts["ok"]
    assert any("package" in a["what"] for a in agent_alerts["alerts"])
    assert not any("baby" in a["what"].lower() or "playing" in a["what"].lower() for a in agent_alerts["alerts"])

    # Empty-home rule hides presence/arrival alerts from agents too
    b.save(Rule("empty-home", "empty_home", "share", True, {}))
    agent_alerts2 = api.recent_alerts(g, hours=24)
    assert not any("person" in a["what"] or "arrived" in a["what"] for a in agent_alerts2["alerts"])


def test_webhook_delivery_skips_withheld_alerts_and_delivers_allowed():
    m = Memory()
    m.add_camera("porch", "Porch cam", "porch")
    b = Boundaries(m, TZ)
    ws = Watchers(m, boundaries=b)
    pipe = Pipeline(m, boundaries=b, watchers=ws)
    ws.save(Watcher("hook", "Local hook", "item_appeared",
                    params={"cameras": ["porch"]}, cooldown_s=0, webhook_url="http://127.0.0.1:9999/hook"))

    # Jewelry is in valuables (withheld): webhook must NOT fire
    outs_val = feed(pipe, "porch", S(objects=[("jewelry box", "bench")]), NOW - timedelta(minutes=10))
    # Parcel is allowed: webhook MUST fire
    outs_pkg = feed(pipe, "porch", S(objects=[("parcel", "mat")]), NOW - timedelta(minutes=5))
    all_alerts = [a for o in outs_val + outs_pkg for a in o.alerts]
    assert len(all_alerts) == 2

    posted = []

    def handler(req):
        posted.append(req.read().decode())
        return httpx.Response(200)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    delivered = asyncio.run(ws.deliver_webhooks(all_alerts, client=client))
    assert delivered == 1
    assert len(posted) == 1 and "parcel" in posted[0] and "jewelry" not in posted[0]


def test_resident_watcher_and_alert_routes():
    m = Memory()
    m.add_camera("porch", "Porch cam", "porch")
    b = Boundaries(m, TZ)
    ws = Watchers(m, boundaries=b)
    pipe = Pipeline(m, boundaries=b, watchers=ws)
    c = TestClient(build_app(Bridge(pipe), start_bridge=False, policy=Policy(m), boundaries=b, clock=lambda: NOW))

    r = c.put("/api/watchers/porch-pkg", json={"name": "Porch Package", "kind": "item_appeared",
                                               "params": {"subjects": ["package"]}, "cooldown_s": 60})
    assert r.status_code == 200 and r.json()["kind"] == "item_appeared"
    assert len(c.get("/api/watchers").json()["watchers"]) == 1
    feed(pipe, "porch", S(objects=[("package", "step")]), NOW - timedelta(minutes=1))
    assert len(c.get("/api/alerts").json()["alerts"]) == 1
    assert c.delete("/api/watchers/porch-pkg").json() == {"deleted": True}
