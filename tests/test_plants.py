"""Plant watcher: checks only when the room is empty and lit, two agreeing checks before a change,
schedule reminders that need no model, and the "plants" permission plus house rules for agents."""
import asyncio
import io
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from PIL import Image
from starlette.testclient import TestClient

from vestibule.agent_api import AgentAPI
from vestibule.boundaries import Boundaries, Rule
from vestibule.bridge import Bridge
from vestibule.household import Household
from vestibule.ingest import Pipeline
from vestibule.memory import Memory, parse_iso
from vestibule.plants import (PROMPT, Plant, PlantWatcher, close_up, in_view, lit_enough, look, parse_box, score, soil_class,
                              why)
from vestibule.policy import Policy
from vestibule.privacy import PrivacyError
from vestibule.scene import normalize
from vestibule.watchers import Watcher, Watchers
from vestibule.web import build_app

TZ = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 20, 15, 0, tzinfo=timezone.utc)  # 10:00 at home
GREEN, DARK, NIGHT = (60, 140, 60), (10, 25, 10), (120, 120, 120)


def picture(rgb=GREEN, size=(320, 240)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, rgb).save(buf, "JPEG")
    return buf.getvalue()


def scene(people=0):
    return normalize({"summary": "", "people": {"count": people, "activities": []}})


class Asker:
    """The home's vision model: hands back the given answers in turn (the last one repeats)."""

    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    async def __call__(self, images, prompt):
        self.calls.append((images, prompt))
        a = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(a, Exception):
            raise a
        return a


def ans(health=3, soil="moist", plant=True, why="firm and green"):
    return {"plant": plant, "health": health, "why": why, "soil": soil}


def learn(pw, p, start=NOW, scores=(3, 3, 3, 3, 3, 3)):
    """A plant's first checks, which set its usual score. Returns when the next check is due."""
    pw.ask = Asker(*[ans(s) for s in scores])
    for i in range(len(scores)):
        assert run(pw.check(pw.get(p.id), picture(), start + timedelta(hours=3 * i))) == []
    return start + timedelta(hours=3 * len(scores))


@pytest.fixture
def home():
    m = Memory()
    m.add_camera("living", "Living room cam", "living room")
    m.add_camera("bedroom", "Bedroom cam", "bedroom")
    b = Boundaries(m, TZ)  # recommended rules on: bedrooms private
    ws = Watchers(m, boundaries=b)
    clock = {"now": NOW}
    pw = PlantWatcher(m, ask=Asker(ans()), boundaries=b, watchers=ws, clock=lambda: clock["now"])
    return m, b, ws, pw, clock


def run(coro):
    return asyncio.run(coro)


def kinds(m):
    return [e["kind"] for e in m.events(None, None, limit=100)]


def test_model_answers_become_scores_and_states():
    assert score({"health": 2}) == 2 and score({"health": "4"}) == 4 and score({"health": "2/5"}) == 2
    assert score({"health": 3.0}) == 3 and score({"health": 7}) is None and score({"health": "good"}) is None
    assert score({"health": True}) is None and score({"health": 2.5}) is None and score({}) is None
    assert why({"why": "  leaves   drooping. "}) == "leaves drooping" and why({}) == ""
    assert soil_class("bone dry") == "dry" and soil_class("damp") == "moist" and soil_class("soggy") == "wet"
    assert soil_class("soil hidden by leaves") == "" and soil_class("can't tell") == ""
    assert in_view({"plant": True}) is True and in_view({"plant": "no"}) is False and in_view({}) is None
    assert parse_box("0.1, 0.5, 0.4, 0.95") == (0.1, 0.5, 0.4, 0.95) and parse_box("") is None
    for bad in ("0.5,0.5,0.4,0.9", "0,0,1", "a,b,c,d", "0,0,1.5,1", "0,0,0.01,0.01"):
        with pytest.raises(ValueError):
            parse_box(bad)
    assert "1-5" in PROMPT and "soil" in PROMPT and "can't tell" in PROMPT


def test_close_up_is_the_box_and_judges_light():
    im = Image.new("RGB", (400, 300), (0, 0, 0))
    im.paste(Image.new("RGB", (100, 100), GREEN), (200, 150))
    buf = io.BytesIO()
    im.save(buf, "JPEG")
    whole, light, colour = close_up(buf.getvalue(), None)
    assert not lit_enough(light, colour)                       # mostly a dark room
    jp, light, colour = close_up(buf.getvalue(), (0.5, 0.5, 0.75, 0.83))
    assert lit_enough(light, colour)                           # the plant's corner is lit and green
    assert Image.open(io.BytesIO(jp)).size[0] < 400 and b"Exif" not in jp
    assert not lit_enough(*close_up(picture(DARK), None)[1:])  # too dark to judge colours
    assert not lit_enough(*close_up(picture(NIGHT), None)[1:])  # night vision: black and white


def test_worse_than_its_own_usual_twice_in_a_row(home):
    m, b, ws, pw, clock = home
    p = pw.save("Fern", "living")
    assert pw.get(p.id).leaves() == "learning what's usual"
    t0 = learn(pw, p, scores=(3, 3, 4, 3, 2, 3))          # one odd reading either way doesn't move the median
    got = pw.get(p.id)
    assert got.usual == 3 and got.health == "usual" and got.leaves() == "as usual (3/5)"
    pw.ask = Asker(ans(2, why="leaves drooping"), ans("can't tell"), ans(2, why="leaves drooping"),
                   ans(2, why="leaves drooping"), ans(3), ans(4), ans(3))
    out = [run(pw.check(pw.get(p.id), picture(), t0 + timedelta(hours=3 * i))) for i in range(7)]
    assert [[c.text() for c in o] for o in out] == [
        [], [], [],                                        # once, then unsure (starts over), then once again
        ["Fern looks worse than usual (2/5, usually 3/5: leaves drooping)"],
        [], ["Fern looks like its usual self again"], []]
    assert pw.get(p.id).leaves() == "as usual (3/5)"
    assert kinds(m) == ["plant_unwell", "plant_recovered"]
    between = Plant("x", "Fern", "living", usual=3.0, health="worse", score=3, why="firm")
    assert between.leaves() == "worse than usual, maybe recovering (3/5, usually 3/5)"


def test_soil_tracks_watering(home):
    m, b, ws, pw, clock = home
    p = pw.save("Monstera", "living")
    pw.ask = Asker(ans(soil="moist"), ans(soil="moist"), ans(soil="dry"), ans(soil="dry"), ans(soil="moist"), ans(soil="moist"))
    out = [run(pw.check(pw.get(p.id), picture(), NOW + timedelta(hours=3 * i))) for i in range(6)]
    assert [[c.kind for c in o] for o in out] == [[], [], [], ["plant_needs_water"], [], ["plant_watered"]]
    assert out[3][0].text() == "Monstera needs water (soil looks dry)"
    assert out[5][0].text() == "Monstera watered (soil looks moist again)"
    assert parse_iso(pw.get(p.id).last_watered) == NOW + timedelta(hours=15)    # the count starts again here


def test_schedule_reminds_once_per_watering_without_any_model(home):
    m, b, ws, pw, clock = home
    pw.ask = None
    p = pw.save("Basil", "living", water_every_days=7)
    assert pw.remind(NOW + timedelta(days=30)) == []          # never watered: no count to go by
    pw.watered(p.id, NOW)
    assert pw.remind(NOW + timedelta(days=6)) == []
    got = pw.remind(NOW + timedelta(days=7, hours=2))
    assert [c.text() for c in got] == ["Basil needs water (due: every 7 days, last watered 7 days ago)"]
    assert pw.remind(NOW + timedelta(days=8)) == []           # one reminder per watering
    pw.watered(p.id, NOW + timedelta(days=8))
    assert pw.remind(NOW + timedelta(days=14)) == []
    assert len(pw.remind(NOW + timedelta(days=15, hours=1))) == 1
    assert kinds(m).count("plant_needs_water") == 2 and kinds(m).count("plant_watered") == 2
    row = [r for r in pw.status(NOW + timedelta(days=15, hours=1)) if r["id"] == p.id][0]
    assert row["needs_water"] and row["water_why"].startswith("due") and parse_iso(row["next_watering"]) == NOW + timedelta(days=15)


def test_dry_soil_is_the_reminder_so_the_schedule_doesnt_repeat_it(home):
    m, b, ws, pw, clock = home
    p = pw.save("Fern", "living", water_every_days=5)
    pw.watered(p.id, NOW)
    pw.ask = Asker(ans(soil="dry"))
    for i in range(2):
        run(pw.check(pw.get(p.id), picture(), NOW + timedelta(days=4, hours=3 * i)))
    assert kinds(m).count("plant_needs_water") == 1
    assert pw.remind(NOW + timedelta(days=6)) == []


def test_marking_watered_doesnt_count_twice(home):
    m, b, ws, pw, clock = home
    p = pw.save("Fern", "living")
    pw.ask = Asker(ans(soil="dry"))
    run(pw.check(pw.get(p.id), picture(), NOW))
    run(pw.check(pw.get(p.id), picture(), NOW + timedelta(hours=3)))
    pw.watered(p.id, NOW + timedelta(hours=4))                 # the resident says so first
    pw.ask = Asker(ans(soil="moist"))
    run(pw.check(pw.get(p.id), picture(), NOW + timedelta(hours=6)))
    run(pw.check(pw.get(p.id), picture(), NOW + timedelta(hours=9)))
    assert kinds(m) == ["plant_needs_water", "plant_watered"]
    assert [e["text"] for e in m.events(None, None)][1] == "Fern watered (marked by you)"


def test_checks_wait_for_an_empty_lit_room_and_the_interval(home):
    m, b, ws, pw, clock = home
    p = pw.save("Fern", "living", box="0.1,0.5,0.4,0.95")
    ask = pw.ask = Asker(ans())

    async def frame(img, people, ts):
        pw.tick("living", img, scene(people), ts)
        await pw.drain()

    run(frame(picture(), 1, NOW))                                   # someone's in the room
    assert ask.calls == [] and pw.get(p.id).last_check is None
    run(frame(picture(), 0, NOW + timedelta(seconds=10)))           # within 30 s of the last look: skipped
    assert ask.calls == []
    run(frame(picture(DARK), 0, NOW + timedelta(minutes=1)))        # lights off
    run(frame(picture(NIGHT), 0, NOW + timedelta(minutes=2)))       # night vision
    assert ask.calls == [] and pw.get(p.id).last_check is None
    run(frame(picture(), 0, NOW + timedelta(minutes=3)))
    assert len(ask.calls) == 1 and ask.calls[0][1] == PROMPT
    assert Image.open(io.BytesIO(ask.calls[0][0][0])).size != (320, 240)   # only the plant's part of the frame
    run(frame(picture(), 0, NOW + timedelta(hours=2)))              # not due yet
    assert len(ask.calls) == 1
    run(frame(picture(), 0, NOW + timedelta(hours=3, minutes=3)))
    assert len(ask.calls) == 2
    pw.save("Fern", "living", box="0.1,0.5,0.4,0.95", enabled=False, plant_id=p.id)
    run(frame(picture(), 0, NOW + timedelta(hours=7)))              # paused
    assert len(ask.calls) == 2
    run(frame(picture(), 0, NOW + timedelta(hours=8)))
    assert len(ask.calls) == 2 and m.camera("living") is not None


def test_plant_out_of_view_changes_nothing(home):
    m, b, ws, pw, clock = home
    p = pw.save("Fern", "living")
    pw.ask = Asker(ans(1, plant=False))
    for i in range(8):
        run(pw.check(pw.get(p.id), picture(), NOW + timedelta(hours=3 * i)))
    got = pw.get(p.id)
    assert got.in_view is False and got.health == "" and got.usual is None and kinds(m) == []   # doesn't count to its usual


def test_moving_a_plant_learns_its_usual_again(home):
    m, b, ws, pw, clock = home
    p = pw.save("Fern", "living")
    t0 = learn(pw, p)
    pw.ask = Asker(ans(1))
    for i in range(2):
        run(pw.check(pw.get(p.id), picture(), t0 + timedelta(hours=3 * i)))
    assert pw.get(p.id).health == "worse" and pw.get(p.id).leaves().startswith("worse than usual (1/5, usually 3/5")
    pw.save("Fern", "living", box="0.5,0.5,0.9,0.9", plant_id=p.id)
    got = pw.get(p.id)
    assert got.health == "" and got.usual is None and got.last_check is None and got.box == (0.5, 0.5, 0.9, 0.9)
    learn(pw, p, start=t0 + timedelta(days=1), scores=(1, 1, 1, 1, 1, 1))   # a different spot: its own usual
    assert pw.get(p.id).usual == 1 and pw.get(p.id).health == "usual"
    with pytest.raises(ValueError):
        pw.save("Fern", "garage")
    with pytest.raises(ValueError):
        pw.save("  ", "living")
    with pytest.raises(ValueError):
        pw.save("Fern", "living", water_every_days=500)
    with pytest.raises(ValueError):
        pw.watered("nope")
    assert pw.delete(p.id) and not pw.delete(p.id) and pw.list() == []


def test_a_failing_model_waits_for_the_next_due_time(home):
    m, b, ws, pw, clock = home
    p = pw.save("Fern", "living")
    pw.ask = ask = Asker(RuntimeError("model crashed"), None, ans())

    async def frames(*hours):
        for h in hours:
            pw.tick("living", picture(), scene(0), NOW + timedelta(hours=h))
            await pw.drain()
    run(frames(0, 0.5, 1, 2.9))
    assert len(ask.calls) == 1 and pw.get(p.id).last_check is not None
    run(frames(3, 3.5))
    assert len(ask.calls) == 2                              # no answer at all: also counted
    run(frames(6))
    assert len(ask.calls) == 3 and pw.get(p.id).score == 3


def test_a_model_that_isnt_local_stops_the_checks(home):
    m, b, ws, pw, clock = home
    pw.save("Fern", "living")
    pw.ask = Asker(PrivacyError("refusing to send home images to http://cloud.example"))
    run(pw.check_camera("living", picture(), NOW))
    assert pw.ask is None and "plant checks stopped" in pw.error and kinds(m) == []


def test_house_rules_apply_before_anything_is_recorded(home):
    m, b, ws, pw, clock = home
    b.save(Rule("no-living", "rooms", "record", True, {"rooms": ["living room"]}))
    p = pw.save("Fern", "living", water_every_days=2)
    ask = pw.ask = Asker(ans(1))
    for i in range(2):
        run(pw.check(pw.get(p.id), picture(), NOW + timedelta(hours=3 * i)))
    assert ask.calls == []                                     # never even looked at
    pw.watered(p.id, NOW)
    assert pw.remind(NOW + timedelta(days=3)) and kinds(m) == []


def test_watchers_fire_on_plant_events(home):
    m, b, ws, pw, clock = home
    ws.save(Watcher("plants", "Plants", "plant_event", True, {}, 0.0, ""))
    ws.save(Watcher("fern-only", "Fern only", "plant_event", True, {"subjects": ["fern"], "events": ["unwell"]}, 0.0, ""))
    fern, basil = pw.save("Fern", "living"), pw.save("Basil", "living")
    for p in (fern, basil):
        t0 = learn(pw, p)
    pw.ask = Asker(ans(2, "dry", why="brown tips"))
    for i in range(2):
        for p in (fern, basil):
            run(pw.check(pw.get(p.id), picture(), t0 + timedelta(hours=3 * i)))
    alerts = ws.alerts(limit=20)
    by = {}
    for a in alerts:
        by.setdefault(a["watcher_id"], []).append(a["text"])
    assert by["fern-only"] == ["Fern only: Fern looks worse than usual (2/5, usually 3/5: brown tips) in living room"]
    # one alert per plant check (a watcher's usual rule), so the first finding is the one sent
    assert sorted(by["plants"]) == ["Plants: Basil looks worse than usual (2/5, usually 3/5: brown tips) in living room",
                                    "Plants: Fern looks worse than usual (2/5, usually 3/5: brown tips) in living room"]


def test_agents_need_the_plants_permission_and_house_rules_apply(home):
    m, b, ws, pw, clock = home
    pol = Policy(m)
    api = AgentAPI(m, pol, clock=lambda: clock["now"], tz=TZ, boundaries=b, plants=pw)
    fern, ivy = pw.save("Fern", "living", water_every_days=7), pw.save("Ivy", "bedroom")
    start = NOW - timedelta(hours=27)
    for p in (fern, ivy):
        t0 = learn(pw, p, start=start)
    pw.ask = Asker(ans(2, "dry", why="yellow leaves"))
    for i in range(2):
        for p in (fern, ivy):
            run(pw.check(pw.get(p.id), picture(), t0 + timedelta(hours=3 * i)))
    without, _ = pol.add_grant("coach", kinds=("presence",), now=NOW)
    r = api.plants_status(without)
    assert not r["ok"] and "plants" in r["error"]
    g, _ = pol.add_grant("gardener", kinds=("plants",), now=NOW)
    r = api.plants_status(g)
    assert r["ok"] and [x["plant"] for x in r["plants"]] == ["Fern"]          # the bedroom is private
    fx = r["plants"][0]
    assert fx["leaves"] == "worse than usual (2/5, usually 3/5: yellow leaves)" and fx["soil"] == "dry"
    assert fx["needs_water"] and fx["why"] == "soil looks dry" and fx["room"] == "living room" and fx["last_checked"]
    assert sorted(e["what"] for e in r["last_7_days"]) == [
        "Fern looks worse than usual (2/5, usually 3/5: yellow leaves)", "Fern needs water (soil looks dry)"]
    agg, _ = pol.add_grant("summary", kinds=("plants",), detail="aggregate", now=NOW)
    assert api.plants_status(agg) == {"ok": True, "plants": 1, "need_water": 1, "worse_than_usual": 1}
    b.save(Rule("hide-fern", "words", "share", True, {"words": ["fern"]}))
    r = api.plants_status(g)
    assert r["plants"] == [] and r["last_7_days"] == []
    log = pol.audit(limit=20)
    assert {(x["agent_id"], x["decision"]) for x in log if x["tool"] == "plants_status"} >= {
        (without.id, "denied"), (g.id, "allowed")}


def test_pipeline_checks_plants_from_camera_frames(home, monkeypatch):
    m, b, ws, pw, clock = home
    from vestibule import ingest
    from vestibule.vlm import SceneResult

    async def fake(image, *, provenance, config, prompt):
        return SceneResult(ok=True, scene=scene(0))
    monkeypatch.setattr(ingest, "describe", fake)
    pipe = Pipeline(m, boundaries=b, household=Household(m), watchers=ws, plants=pw)
    p = pw.save("Fern", "living")
    pw.ask = ask = Asker(ans(2))

    async def frames():
        for i in range(2):
            await pipe.process_frame("living", picture(), NOW + timedelta(hours=3 * i))
            await pw.drain()
    run(frames())
    assert len(ask.calls) == 2 and pw.get(p.id).score == 2
    assert m.db.execute("SELECT COUNT(*) FROM plant_checks WHERE plant_id=?", (p.id,)).fetchone()[0] == 2


def test_resident_page_adds_waters_pauses_and_deletes(home):
    m, b, ws, pw, clock = home
    pipe = Pipeline(m, boundaries=b, household=Household(m), watchers=ws, plants=pw)
    c = TestClient(build_app(Bridge(pipe), start_bridge=False, policy=Policy(m), boundaries=b, clock=lambda: NOW))
    r = c.post("/api/plants", json={"name": "Fern", "camera_id": "living", "box": "0.1,0.5,0.4,0.95", "water_every_days": 7})
    assert r.status_code == 200, r.text
    pid = r.json()["id"]
    assert c.post("/api/plants", json={"name": "X", "camera_id": "nope"}).status_code == 400
    assert c.post("/api/plants", json={"name": "X", "camera_id": "living", "box": "1,1,0,0"}).status_code == 400
    d = c.get("/api/plants").json()
    assert [p["name"] for p in d["plants"]] == ["Fern"] and d["plants"][0]["room"] == "living room"
    assert d["plants"][0]["leaves"] == "learning what's usual"
    assert d["checking"] and {x["id"] for x in d["cameras"]} == {"living", "bedroom"}
    assert c.post(f"/api/plants/{pid}/watered").status_code == 200
    d = c.get("/api/plants").json()
    assert d["plants"][0]["next_watering"] and [e["text"] for e in d["recent"]] == ["Fern watered (marked by you)"]
    p = d["plants"][0]
    r = c.put(f"/api/plants/{pid}", json={**p, "enabled": False})
    assert r.status_code == 200 and r.json()["enabled"] is False and r.json()["box"] == [0.1, 0.5, 0.4, 0.95]
    assert c.delete(f"/api/plants/{pid}").json() == {"deleted": True}
    assert c.get("/api/plants").json()["plants"] == []
    assert c.post("/api/plants/nope/watered").status_code == 400
    page = c.get("/").text
    assert 'data-tab="plants"' in page and "views.plants" in page


def test_try_a_picture_without_saving_anything(home):
    m, b, ws, pw, clock = home
    out = run(look(Asker(ans("2/5", "bone dry", why="yellow leaves")), picture(), "0.1,0.1,0.9,0.9"))
    assert out["lit_enough"] and out["score"] == 2 and out["why"] == "yellow leaves" and out["soil"] == "dry"
    assert out["plant_in_view"]
    night = run(look(Asker(ans()), picture(NIGHT)))
    assert night["lit_enough"] is False and "model_said" not in night
    assert pw.list() == [] and kinds(m) == []


def test_cli_adds_lists_and_waters(tmp_path, monkeypatch, capsys):
    from vestibule.__main__ import main
    db = tmp_path / "v.db"
    Memory(str(db)).add_camera("living", "Living room cam", "living room")
    monkeypatch.setenv("VESTIBULE_DB", str(db))
    assert main(["plants", "add", "Fern", "--camera", "living", "--water-every", "7", "--box", "0.1,0.5,0.4,0.95"]) in (None, 0)
    pid = capsys.readouterr().out.split()[1].rstrip(":")
    assert main(["plants", "watered", pid]) in (None, 0)
    assert "Fern watered; next one due" in capsys.readouterr().out
    main(["plants", "list"])
    out = capsys.readouterr().out
    assert "Fern" in out and "living room" in out and "next watering" in out
    assert main(["plants", "edit", pid, "--off", "--water-every", "0"]) in (None, 0)
    main(["plants", "list"])
    out = capsys.readouterr().out
    assert "off" in out and "no schedule" in out
    assert main(["plants", "add", "Ivy", "--camera", "garage"]) == 2
    assert "unknown camera" in capsys.readouterr().err
    assert main(["plants", "remove", pid]) in (None, 0) and "removed" in capsys.readouterr().out
