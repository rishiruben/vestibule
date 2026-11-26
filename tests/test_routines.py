from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from vestibule.agent_api import AgentAPI
from vestibule.boundaries import Boundaries, Rule
from vestibule.ingest import Pipeline
from vestibule.memory import Memory
from vestibule.policy import Policy, PolicyView
from vestibule.routines import routine_baseline, stitch_object_trail
from vestibule.scene import normalize

TZ = ZoneInfo("America/New_York")
NOW = datetime(2026, 11, 26, 11, 0, tzinfo=TZ).astimezone(timezone.utc)


def S(people=0, acts=(), pets=(), objects=()):
    return normalize({"people": {"count": people, "activities": list(acts)},
                      "pets": [{"kind": k, "activity": a} for k, a in pets],
                      "objects": [{"name": n, "location": l} for n, l in objects]})


def feed(pipe, cam, scene, start, n=3):
    for i in range(n):
        pipe.process_scene(cam, scene, start + timedelta(seconds=10 * i))


def test_cross_room_stitch_both_orders_and_privacy_filter():
    m = Memory()
    m.add_camera("kitchen", "Kitchen cam", "kitchen")
    m.add_camera("living", "Living cam", "living room")
    m.add_camera("bedroom", "Bedroom cam", "bedroom")
    b = Boundaries(m, TZ)  # bedroom is private by default
    pipe = Pipeline(m, boundaries=b)
    pol = Policy(m)
    api = AgentAPI(m, pol, clock=lambda: NOW, tz=TZ, boundaries=b)

    t0 = NOW - timedelta(hours=2)
    # 1. Standard gone -> appeared move: kitchen -> living room
    feed(pipe, "kitchen", S(objects=[("keys", "counter")]), t0)
    feed(pipe, "kitchen", S(), t0 + timedelta(minutes=5), 6)
    feed(pipe, "living", S(objects=[("keys", "coffee table")]), t0 + timedelta(minutes=7))

    # 2. Overlapping hysteresis (appeared before gone): living room -> bedroom (private!)
    feed(pipe, "bedroom", S(objects=[("keys", "nightstand")]), t0 + timedelta(minutes=20))
    feed(pipe, "living", S(), t0 + timedelta(minutes=21), 6)

    # 3. Also move living -> kitchen in appeared-before-gone order
    feed(pipe, "kitchen", S(objects=[("keys", "hook")]), t0 + timedelta(minutes=40))
    feed(pipe, "bedroom", S(), t0 + timedelta(minutes=41), 6)

    g, _ = pol.add_grant("Hermes", kinds=["presence", "objects"], detail="summary", history_hours=24, now=NOW)
    res = api.where_is(g, "keys")
    assert res["found"] is True and res["trail"]
    moves = [x for x in res["trail"] if x["kind"] == "cross_room_move"]
    assert any(x["from_room"] == "kitchen" and x["to_room"] == "living room" for x in moves)
    assert "bedroom" not in str(res)

    # Direct Memory trail test for appeared-before-gone stitching
    m2 = Memory()
    m2.add_camera("a", "Cam A", "kitchen")
    m2.add_camera("b", "Cam B", "office")
    p2 = Pipeline(m2)
    feed(p2, "a", S(objects=[("wallet", "counter")]), t0)
    feed(p2, "b", S(objects=[("wallet", "desk")]), t0 + timedelta(minutes=4))
    feed(p2, "a", S(), t0 + timedelta(minutes=5), 6)
    trail2 = stitch_object_trail(m2, "wallet")
    assert any(x["kind"] == "cross_room_move" and x["from_room"] == "kitchen" and x["to_room"] == "office"
               for x in trail2)


def test_routine_baseline_pet_overdue_and_night_anomaly_and_empty_home():
    m = Memory()
    m.add_camera("kitchen", "Kitchen cam", "kitchen")
    m.add_camera("porch", "Porch cam", "porch")
    b = Boundaries(m, TZ, seed_defaults=False)
    pipe = Pipeline(m, boundaries=b)

    # Sparse history first: only 1 prior day -> no notes/anomalies yet
    d1 = datetime(2026, 11, 24, 8, 0, tzinfo=TZ)
    feed(pipe, "kitchen", S(1, ["cooking"], pets=[("dog", "eating")]), d1)
    feed(pipe, "kitchen", S(), d1 + timedelta(minutes=30), 4)
    pol = Policy(m)
    g, _ = pol.add_grant("Hermes", kinds=["presence", "activities", "pets"], detail="summary",
                         history_hours=None, now=NOW)
    api = AgentAPI(m, pol, clock=lambda: NOW, tz=TZ, boundaries=b)
    assert api.routine_status(g)["notes"] == []

    # Add 2nd prior day: dog at 8am, porch quiet at night
    d2 = datetime(2026, 11, 25, 8, 15, tzinfo=TZ)
    feed(pipe, "kitchen", S(1, ["cooking"], pets=[("dog", "eating")]), d2)
    feed(pipe, "kitchen", S(), d2 + timedelta(minutes=30), 4)
    feed(pipe, "porch", S(1, ["walking"]), datetime(2026, 11, 24, 15, 0, tzinfo=TZ))
    feed(pipe, "porch", S(), datetime(2026, 11, 24, 15, 10, tzinfo=TZ), 4)
    feed(pipe, "porch", S(1, ["walking"]), datetime(2026, 11, 25, 16, 0, tzinfo=TZ))
    feed(pipe, "porch", S(), datetime(2026, 11, 25, 16, 10, tzinfo=TZ), 4)

    # Today at 2am: unusual porch arrival; NOW is 11am and dog hasn't been seen today
    feed(pipe, "porch", S(1, ["standing"]), datetime(2026, 11, 26, 2, 15, tzinfo=TZ))

    res = api.routine_status(g, days=7)
    assert res["ok"] and res["days_analyzed"] == 3
    assert res["pet_routines"][0]["overdue"] is True
    assert any("dog is usually seen by 8:00" in n for n in res["notes"])
    assert any(a["room"] == "porch" and a["hour"] == 2 for a in res["anomalies"])
    assert any("Unusual activity in porch around 02:00" in n for n in res["notes"])

    # Empty-home rule hides presence anomalies while keeping pet routines
    b.save(Rule("empty-home", "empty_home", "share", True, {}))
    res2 = routine_baseline(PolicyView(m, g, NOW, b.share_filter()), now=NOW, tz=TZ, days=7)
    assert res2["anomalies"] == []
    assert len(res2["pet_routines"]) == 1
