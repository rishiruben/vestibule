"""Workout sets: saved from the workout page, reviewed by local models, private frames, text for agents."""
import asyncio
import base64
import os
import stat
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from starlette.testclient import TestClient

import vestibule.workouts as wk
from test_frames import KEY, jpeg
from vestibule.agent_api import AgentAPI
from vestibule.boundaries import Boundaries, Rule
from vestibule.bridge import Bridge
from vestibule.frames import FrameStore
from vestibule.ingest import Pipeline
from vestibule.llm import LLMConfig, LLMReply
from vestibule.memory import Memory
from vestibule.policy import Policy
from vestibule.web import build_app
from vestibule.workouts import WorkoutStore, coach_facts, plain_summary

TZ = ZoneInfo("America/New_York")
NOW = (datetime.now(timezone.utc) - timedelta(days=1)).replace(hour=18, minute=0, second=0, microsecond=0)
LM = [{"x": 0.5, "y": 0.5, "visibility": 0.9}] * 33


def summary(n=5, shallow=(2, 4), exercise="squat"):
    reps = [{"n": i, "t": 2000 * i, "bottom_t": 2000 * i - 900, "depth": 112 if i in shallow else 88, "rom": 70,
             "flags": ([{"id": "depth", "say": "Go lower: aim for hips level with your knees", "joints": [23, 25, 27], "value": 112}]
                       if i in shallow else [])} for i in range(1, n + 1)]
    return {"exercise": exercise, "label": "Squat", "count": n, "form": round(100 * (n - len(shallow)) / n), "seconds": 2.0 * n,
            "pose_coverage": 0.98, "issues": ([{"id": "depth", "say": "Go lower: aim for hips level with your knees", "reps": list(shallow)}]
                                              if shallow else []), "reps": reps, "version": "1.0.0"}


def payload(**kw):
    b64 = "data:image/jpeg;base64," + base64.b64encode(jpeg()).decode()
    return {"summary": summary(**kw), "frames": [{"rep": 2, "kind": "flag", "jpeg": b64, "landmarks": LM},
                                                  {"rep": 1, "kind": "good", "jpeg": b64, "landmarks": LM},
                                                  {"rep": 99, "kind": "flag", "jpeg": b64, "landmarks": LM},     # no such rep: ignored
                                                  {"rep": 3, "kind": "flag", "jpeg": "not an image", "landmarks": LM}]}


def home(tmp_path):
    m = Memory()
    m.add_camera("gym", "Garage cam", "garage")
    m.add_camera("bedroom", "Bedroom cam", "bedroom")
    b = Boundaries(m, TZ)
    fs = FrameStore(m, tmp_path / "frames", key=KEY)
    return m, b, fs, WorkoutStore(m, fs, boundaries=b)


def test_a_set_is_saved_with_encrypted_frames_and_bad_input_is_refused(tmp_path):
    m, b, fs, ws = home(tmp_path)
    sid = ws.save(payload(), camera_id="gym", now=NOW)
    s = ws.get(sid)
    assert s["reps"] == 5 and s["form"] == 60 and s["status"] == "saved" and s["summary"]["issues"][0]["reps"] == [2, 4]
    assert [(f["rep"], f["kind"]) for f in s["frames"]] == [(1, "good"), (2, "flag")]  # bad and unknown frames skipped
    files = list((tmp_path / "frames").glob("*.vbw"))
    assert len(files) == 2 and all(stat.S_IMODE(os.stat(f).st_mode) == 0o600 for f in files)
    assert b"JFIF" not in files[0].read_bytes() and ws.frame(sid, 2)[:2] == b"\xff\xd8"
    fs.purge(NOW)  # the saved-frames purge must not treat workout frames as orphans
    assert len(list((tmp_path / "frames").glob("*.vbw"))) == 2
    for bad in ({"summary": {**summary(), "count": 9}}, {"summary": {}}):
        with pytest.raises(ValueError):
            ws.save(bad, now=NOW)
    other = ws.get(ws.save({"summary": summary(exercise="yoga")}, camera_id="gym", now=NOW))   # no list: any exercise counts
    assert other["exercise"] == "other" and other["summary"]["label"] == "Exercise" and other["summary"]["counter"] == "any"
    ws.delete(other["id"])
    private = ws.save(payload(), camera_id="bedroom", now=NOW)  # private room: kept here, never shared (see the agent test)
    b.save(Rule("no-garage", "cameras", "record", True, {"cameras": ["gym"]}))
    with pytest.raises(ValueError):  # a "never record" rule: the set isn't stored at all
        ws.save(payload(), camera_id="gym", now=NOW)
    assert ws.delete(sid) and ws.delete(private) and not list((tmp_path / "frames").glob("*.vbw"))


def test_frames_expire_with_saved_frames_but_numbers_stay(tmp_path):
    m, b, fs, ws = home(tmp_path)
    sid = ws.save(payload(), camera_id="gym", now=datetime.now(timezone.utc) - timedelta(days=5))
    assert ws.frame(sid, 2) is None and ws.get(sid)["frames"] == []
    assert ws.purge() == 2 and ws.get(sid)["reps"] == 5


def test_review_names_the_exercise_and_coaches_from_the_numbers_only(tmp_path, monkeypatch):
    m, b, fs, ws = home(tmp_path)
    sid = ws.save(payload(), camera_id="gym", now=NOW)
    seen = {}

    async def vision(self, img, cfg, prompt=None):
        seen["img"] = img[:2]
        return "squat", "fake-vlm"

    async def fake_chat(messages, config=None, client=None):
        seen["prompt"] = messages[-1]["content"]
        return LLMReply(True, "Solid pace. Reps 2 and 4 were shallow, so sit back until your hips reach knee height.", "fake-llm", 0.1)

    monkeypatch.setattr(WorkoutStore, "_ask_vision", vision)
    monkeypatch.setattr(wk, "chat", fake_chat)
    s = asyncio.run(ws.review(sid, llm=LLMConfig(model="fake-llm")))
    assert s["status"] == "done" and s["seen_as"] == "squat" and s["coach_model"] == "fake-llm" and seen["img"] == b"\xff\xd8"
    assert "Go lower" in seen["prompt"] and "reps 2, 4" in seen["prompt"] and "Average time per rep: 2.0 seconds" in seen["prompt"]
    # No model configured: a plain summary instead
    sid2 = ws.save(payload(shallow=()), camera_id="gym", now=NOW)
    s2 = asyncio.run(ws.review(sid2, llm=LLMConfig(model="")))
    assert s2["coach"] == "5 squats, no form problems detected." and s2["coach_model"] is None


def test_a_set_from_the_general_counter_is_saved(tmp_path):
    """Reps counted from how the body repeats have no joint-angle depth and a fractional size."""
    m, b, fs, ws = home(tmp_path)
    s = {"exercise": "other", "label": "Exercise", "counter": "any", "signal": "rAnkleY", "count": 2, "form": 50,
         "seconds": 6.1, "pose_coverage": 1, "version": "2.0.0",
         "issues": [{"id": "short", "say": "Shorter than your best reps: use the full range", "reps": [2]}],
         "reps": [{"n": 1, "t": 2100, "bottom_t": 1500, "depth": None, "rom": 0.79, "flags": []},
                  {"n": 2, "t": 4300, "bottom_t": 3600, "depth": None, "rom": 0.41,
                   "flags": [{"id": "short", "say": "Shorter than your best reps: use the full range", "joints": [], "value": None}]}]}
    saved = ws.get(ws.save({"summary": s}, camera_id="gym", now=NOW))
    assert saved["reps"] == 2 and saved["summary"]["reps"][0]["depth"] is None and saved["summary"]["reps"][1]["rom"] == 0.41


def test_an_unlisted_exercise_is_named_by_confidence_or_asked(tmp_path, monkeypatch):
    from vestibule.questions import QuestionStore
    m, b, fs, _ = home(tmp_path)
    qs = QuestionStore(m, fs)
    ws = WorkoutStore(m, fs, boundaries=b, questions=qs)
    p = payload(shallow=())
    p["summary"] = {**p["summary"], "exercise": "other", "label": "Exercise", "count": 5}
    sure = ws.save(p, camera_id="gym", now=NOW)
    unsure = ws.save(p, camera_id="gym", now=NOW)
    answers = {sure: [("Seated leg extension", 0.97), ("Chest press machine", 0.22)],
               unsure: [("Chest press machine", 0.55), ("Leg extension", 0.5)]}
    current = {}

    async def scored(self, img, cfg):
        return answers[current["id"]], "fake-vlm"
    monkeypatch.setattr(WorkoutStore, "_name_by_confidence", scored)
    current["id"] = sure
    s = asyncio.run(ws.review(sure, llm=LLMConfig(model="")))
    assert s["summary"]["label"] == "Seated leg extension" and s["coach"] == "5 seated leg extensions, no form problems detected."
    current["id"] = unsure
    s = asyncio.run(ws.review(unsure, llm=LLMConfig(model="")))
    assert s["summary"]["label"] == "Exercise" and s["seen_as"] is None          # not sure: no guess recorded...
    (q,) = qs.open()
    assert q["kind"] == "exercise" and q["ref"] == str(unsure) and q["candidates"][0]["name"] == "Chest press machine"
    ws.rename(unsure, "Leg extension")                                            # ...the resident names it
    assert ws.get(unsure)["summary"]["label"] == "Leg extension"
    assert wk._name("") is None and wk._name("x " * 20) is None and wk._name("Squat exercise.") == "Squat"


def test_exercise_names_drop_held_poses_and_other_wordings_and_need_a_clear_lead(tmp_path, monkeypatch):
    # Scores the local model gave on real rep pictures: a push-up looked "more like" a plank, a leg
    # extension and a leg curl were a coin flip, and "Goblet squat" and "Squatting down" are both just a squat.
    d = wk._distinct_names
    assert d([("Plank", 0.97), ("Push-up", 0.89), ("Burpee", 0.81)]) == [("Push-up", 0.89), ("Burpee", 0.81)]
    assert d([("Squat", 0.99), ("Squatting down", 0.85), ("Push ups", 0.36)]) == [("Squat", 0.99), ("Push ups", 0.36)]
    assert d([("Goblet squat", 0.96), ("Squatting down", 0.9), ("Push ups", 0.32)]) == [("Squat", 0.96), ("Push ups", 0.32)]
    assert d([("Bicep curls", 0.9), ("Bicep curl", 0.88), ("Hammer curl", 0.7)]) == [("Bicep curls", 0.9), ("Hammer curl", 0.7)]
    from vestibule.questions import QuestionStore
    m, b, fs, _ = home(tmp_path)
    qs = QuestionStore(m, fs)
    ws = WorkoutStore(m, fs, boundaries=b, questions=qs)
    p = payload(shallow=())
    p["summary"] = {**p["summary"], "exercise": "other", "label": "Exercise", "count": 5}
    sid = ws.save(p, camera_id="gym", now=NOW)

    async def scored(self, img, cfg):
        return [("Seated leg curl", 0.96), ("Leg extension", 0.94)], "fake-vlm"
    monkeypatch.setattr(WorkoutStore, "_name_by_confidence", scored)
    s = asyncio.run(ws.review(sid, llm=LLMConfig(model="")))
    assert s["summary"]["label"] == "Exercise" and [c["name"] for c in qs.open()[0]["candidates"]] == ["Seated leg curl", "Leg extension"]


def test_text_helpers():
    s = summary()
    assert plain_summary(s) == "5 squats. Go lower on reps 2, 4."
    assert any("looked more like push-ups" in f for f in coach_facts(s, seen="Push-ups"))
    assert not any("looked more like" in f for f in coach_facts(s, seen="Barbell squat"))
    assert plain_summary({**s, "label": "Exercise", "issues": []}) == "5 reps, no form problems detected."


def app_for(tmp_path, monkeypatch):
    m = Memory()
    m.add_camera("gym", "Garage cam", "garage")
    b = Boundaries(m, TZ)
    fs = FrameStore(m, tmp_path / "frames", key=KEY)
    pipe = Pipeline(m, boundaries=b, frames=fs)

    async def no_review(self, set_id, vlm=None, llm=None):
        return None
    monkeypatch.setattr(WorkoutStore, "review", no_review)
    app = build_app(Bridge(pipe), start_bridge=False, boundaries=b, clock=lambda: NOW)
    return m, TestClient(app)


def test_workout_api_local_and_paired_phone(tmp_path, monkeypatch):
    m, c = app_for(tmp_path, monkeypatch)
    assert c.get("/workout").status_code == 200 and c.get("/static/repcore.mjs").status_code == 200
    r = c.post("/api/workouts", json=payload())
    assert r.status_code == 200
    sid = r.json()["id"]
    assert c.get("/api/workouts").json()["sets"][0]["reps"] == 5
    assert c.get(f"/api/workouts/{sid}/frames/2").headers["content-type"] == "image/jpeg"
    # From another device on the network (not this machine): only with the camera's pairing token
    phone = {"host": "192.168.1.30:8080"}
    assert c.post("/api/workouts", json=payload(), headers=phone).status_code == 401
    token = m.issue_ingest_token("gym")
    ok = c.post("/api/workouts", json=payload(), headers={**phone, "x-camera-id": "gym", "x-camera-token": token})
    assert ok.status_code == 200
    assert c.get("/api/workouts", headers=phone).status_code == 403          # reading stays on this machine
    assert c.get(f"/api/workouts/{sid}/frames/2", headers=phone).status_code == 403
    assert c.post("/api/workouts", json={"summary": {**summary(), "count": 9}}).status_code == 400
    assert c.delete(f"/api/workouts/{sid}").json()["deleted"] is True


def test_agents_get_text_only_within_their_access_and_the_house_rules(tmp_path):
    m, b, fs, ws = home(tmp_path)
    ws.save(payload(), camera_id="gym", now=NOW - timedelta(hours=2))
    ws.save(payload(shallow=()), camera_id=None, now=NOW - timedelta(hours=1))   # from this computer
    ws.save(payload(), camera_id="bedroom", now=NOW - timedelta(minutes=30))     # a private room
    m.db.execute("UPDATE workout_sets SET coach='Good depth overall.', status='done'")
    pol = Policy(m)
    api = AgentAPI(m, pol, clock=lambda: NOW, tz=TZ, boundaries=b)
    full, _ = pol.add_grant("Coach bot", cameras=["*"], kinds=["workouts"], detail="full", now=NOW)
    r = api.workout_summary(full)
    assert r["ok"] and [s["reps"] for s in r["sets"]] == [5, 5] and r["sets"][0]["coaching"] == "Good depth overall."  # no bedroom set
    assert r["sets"][0]["form_problems"] == [{"what": "Go lower: aim for hips level with your knees", "reps": [2, 4]}]
    assert "frames" not in str(r) and "landmarks" not in str(r)
    garage_only, _ = pol.add_grant("Garage", cameras=["gym"], kinds=["workouts"], detail="summary", now=NOW)
    r = api.workout_summary(garage_only)
    assert len(r["sets"]) == 1 and r["sets"][0]["coaching"] == "5 squats. Go lower on reps 2, 4."
    none, _ = pol.add_grant("Presence only", kinds=["presence"], now=NOW)
    assert not api.workout_summary(none)["ok"]
    b.save(Rule("empty-home", "empty_home", "share", True, {}))    # "agents can't tell whether anyone is home"
    assert api.workout_summary(full)["sets"] == []
