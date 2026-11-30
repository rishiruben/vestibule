import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from vestibule.ingest import Pipeline
from vestibule.memory import Memory
from vestibule.privacy import PrivacyError
from vestibule.scene import normalize
from vestibule.vlm import VLMConfig

T0 = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)


def S(people=0, acts=(), pets=(), objects=()):
    return normalize({"summary": f"{people} people", "people": {"count": people, "activities": list(acts)},
                      "pets": [{"kind": k, "activity": a} for k, a in pets],
                      "objects": [{"name": n, "location": l} for n, l in objects]})


@pytest.fixture
def pipe():
    m = Memory()
    m.add_camera("kitchen", "Kitchen cam", "kitchen")
    m.add_camera("living", "Living room cam", "living room")
    return Pipeline(m, VLMConfig(base_url="http://127.0.0.1:1/v1"))


def feed(pipe, cam, scene, n, start, step=10):
    out = []
    for i in range(n):
        out.append(pipe.process_scene(cam, scene, start + timedelta(seconds=step * i)))
    return out


def test_only_changes_are_stored(pipe):
    feed(pipe, "kitchen", S(1, ["cooking"], objects=[("keys", "counter")]), 30, T0)
    m = pipe.memory
    assert m.db.execute("SELECT COUNT(*) FROM observations").fetchone()[0] == 1
    kinds = [e["kind"] for e in m.events()]
    assert kinds == ["arrived", "activity_started", "object_appeared"]
    now = {s["camera_id"]: s for s in m.now()}
    assert now["kitchen"]["people"] == 1 and now["kitchen"]["activities"] == ["cooking"]
    assert now["living"]["people"] == 0 and now["living"]["updated"] is None


def test_where_is_now_and_last_seen(pipe):
    m = pipe.memory
    feed(pipe, "kitchen", S(objects=[("Keys", "on the kitchen counter")]), 3, T0)
    hit = m.where_is("my keys")[0]
    assert hit["seen_now"] and hit["location"] == "kitchen counter" and hit["room"] == "kitchen"
    assert hit["since"] == "2026-11-20T12:00:10Z"
    # Keys leave the kitchen and turn up in the living room.
    feed(pipe, "kitchen", S(), 7, T0 + timedelta(minutes=5))
    feed(pipe, "living", S(objects=[("keys", "sofa")]), 2, T0 + timedelta(minutes=6))
    hits = m.where_is("keys")
    assert len(hits) == 1 and hits[0]["camera"] == "Living room cam" and hits[0]["location"] == "sofa"
    # Gone everywhere: fall back to the last sighting.
    feed(pipe, "living", S(), 7, T0 + timedelta(minutes=10))  # objects need 6 misses
    last = m.where_is("keys")[0]
    assert not last["seen_now"] and last["last_event"] == "object_gone" and last["location"] == "sofa"
    assert m.where_is("umbrella") == []


def test_events_filters_stats_and_forget(pipe):
    m = pipe.memory
    feed(pipe, "kitchen", S(1, ["cooking"]), 2, T0)
    feed(pipe, "kitchen", S(0), 2, T0 + timedelta(hours=1))
    feed(pipe, "living", S(pets=[("dog", "sleeping")]), 2, T0 + timedelta(hours=2))
    assert [e["kind"] for e in m.events(camera_ids=["kitchen"])] == ["arrived", "activity_started", "left"]
    assert [e["kind"] for e in m.events(T0 + timedelta(minutes=30))] == ["left", "pet_appeared"]
    assert m.events(kinds=["pet_appeared"])[0]["room"] == "living room"
    st = m.stats(T0, T0 + timedelta(days=1))
    assert st["arrivals"] == 1 and st["departures"] == 1 and st["pets_seen"] == ["dog"]
    assert st["activities"] == ["cooking"]
    removed = m.forget(before=T0 + timedelta(minutes=30))
    assert removed == 1
    assert [e["kind"] for e in m.events()] == ["left", "pet_appeared"]  # events cascade with their observation


def test_state_survives_restart(tmp_path):
    db = tmp_path / "home.db"
    m = Memory(db); m.add_camera("kitchen", "Kitchen cam", "kitchen")
    p = Pipeline(m); feed(p, "kitchen", S(1, ["reading"]), 2, T0)
    p2 = Pipeline(Memory(db))
    out = p2.process_scene("kitchen", S(1, ["reading"]), T0 + timedelta(minutes=1))
    assert out.changes == []  # no duplicate "arrived" after restart


def test_unknown_camera_and_home_frames_stay_local(pipe):
    assert not pipe.process_scene("garage", S(1), T0).ok
    pipe.vlm = VLMConfig(base_url="https://cloud.example.com/v1")
    with pytest.raises(PrivacyError):
        asyncio.run(pipe.process_frame("kitchen", b"\xff\xd8", T0))


def test_a_late_description_never_lands_before_what_was_already_found(pipe):
    # The empty room confirms at 12:01:00 from quiet frames; the description of the frame taken at 12:00:56
    # (someone walking in) comes back afterwards. The arrival is filed after the departure, not before it.
    feed(pipe, "kitchen", S(1), 3, T0)
    feed(pipe, "kitchen", S(0), 2, T0 + timedelta(seconds=55), step=5)
    feed(pipe, "kitchen", S(1), 3, T0 + timedelta(seconds=56), step=1)
    ev = pipe.memory.events()
    by_time = sorted(ev, key=lambda e: (e["ts"], e["id"]))
    assert [e["kind"] for e in by_time] == ["arrived", "left", "arrived"]
