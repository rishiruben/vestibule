"""Checked frames: the resident's answers become a private home test set, scored by a local model."""
import argparse
import asyncio
import importlib.util
import io
import json
from datetime import timedelta
from pathlib import Path

from PIL import Image
from starlette.testclient import TestClient

from test_frames import KEY, NOW, S, jpeg, obs, pipeline, run_frames, store
from vestibule.bridge import Bridge
from vestibule.evaluate import is_night, score_check
from vestibule.policy import Policy
from vestibule.scene import normalize
from vestibule.web import build_app


def test_checked_frames_are_kept_only_when_the_resident_says_so(tmp_path):
    m, fs = store(tmp_path)
    m.add_camera("living", "Living", "living room")
    old_checked, old_plain = obs(m, ts=NOW - timedelta(days=10)), obs(m, ts=NOW - timedelta(days=10))
    for o in (old_checked, old_plain):
        fs.save(o, "living", NOW - timedelta(days=10), jpeg())
    fs.label(old_checked, "living", "pet", "cat", "dog")
    assert fs.settings()["checked"] == 1 and fs.label_stats() == {"checked": 1, "right": 0, "by_category": {"pet": {"checked": 1, "right": 0}}}
    assert fs.load(old_checked) is None  # off by default: checked frames expire like the rest
    fs.set_settings(keep_checked=True)
    assert fs.load(old_checked) == jpeg() and fs.load(old_plain) is None
    fs.purge(NOW)
    assert fs.has(old_checked) and not fs.has(old_plain)
    assert [l["truth"] for l in fs.labels()] == ["dog"]
    fs.set_settings(keep_checked=False)
    fs.purge(NOW)
    assert not fs.has(old_checked) and fs.labels() == []  # the test set goes with its frames
    assert fs.label_stats()["checked"] == 1  # the tally of answers stays


def test_score_check_and_night_detection():
    dog = normalize({"pets": [{"kind": "dog"}]})
    both = normalize({"pets": [{"kind": "dog"}, {"kind": "cat"}]})
    empty = normalize({})
    assert score_check(dog, "pet", "cat", "dog") and not score_check(both, "pet", "cat", "dog")
    assert score_check(dog, "pet", "dog", "dog") and not score_check(empty, "pet", "dog", "dog")
    assert score_check(empty, "pet", "cat", "") and not score_check(normalize({"pets": [{"kind": "cat"}]}), "pet", "cat", "")
    remote = normalize({"objects": [{"name": "TV remote", "location": "sofa"}]})
    assert score_check(remote, "object", "phone", "remote") and not score_check(remote, "object", "remote", "")
    assert not score_check(None, "pet", "dog", "dog")
    gray = io.BytesIO(); Image.new("RGB", (64, 36), (90, 90, 90)).save(gray, format="JPEG")
    assert is_night(gray.getvalue()) and not is_night(jpeg((200, 60, 40)))


def test_resident_review_queue_right_and_fix(tmp_path, monkeypatch):
    m, b, fs, pipe = pipeline(tmp_path)
    run_frames(pipe, monkeypatch, "living", [S(0, pets=["cat"])] * 3)
    app = build_app(Bridge(pipe), start_bridge=False, policy=Policy(m), boundaries=b, clock=lambda: NOW + timedelta(minutes=5))
    c = TestClient(app)
    q = c.get("/api/review").json()
    assert [i["subject"] for i in q["items"]] == ["cat"] and q["checks"]["checked"] == 0
    ev = q["items"][0]
    r = c.post(f"/api/events/{ev['id']}/correct", json={"right": "dog"}).json()
    assert r["right"] == "dog"
    assert c.get("/api/review").json()["items"] == []  # checked: out of the queue
    h = c.get("/api/household").json()
    assert h["checks"] == {"checked": 1, "right": 0, "by_category": {"pet": {"checked": 1, "right": 0}}}
    assert fs.labels()[0]["said"] == "cat" and fs.labels()[0]["truth"] == "dog"
    assert c.put("/api/frames/settings", json={"keep_checked": True}).json()["frames"]["keep_checked"] is True
    # A dog later: "Right"
    run_frames(pipe, monkeypatch, "living", [S(0)] * 4 + [S(0, pets=["dog"])] * 3, start=NOW + timedelta(minutes=1))
    item = c.get("/api/review").json()["items"][0]
    assert c.post(f"/api/events/{item['id']}/confirm").json()["checks"]["right"] == 1
    assert c.post("/api/events/999999/confirm").status_code == 400
    left = next(e for e in m.events() if e["kind"] == "pet_left")
    assert c.post(f"/api/events/{left['id']}/confirm").status_code == 400  # a frame of the dog gone can't be checked
    assert all(i["kind"] != "pet_left" for i in c.get("/api/review").json()["items"])


def load_script():
    spec = importlib.util.spec_from_file_location("eval_home", Path(__file__).resolve().parent.parent / "scripts" / "eval_home.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_eval_home_scores_a_local_model_and_keeps_results_private(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("VESTIBULE_SECRETS", str(tmp_path / "s" / "secrets.json"))
    monkeypatch.setattr("vestibule.names.Path.home", lambda: tmp_path)
    db = str(tmp_path / "home.db")
    from vestibule.frames import FrameStore
    from vestibule.household import Household
    from vestibule.ingest import Pipeline
    from vestibule.memory import Memory
    m = Memory(db)
    m.add_camera("living", "Living", "living room")
    fs = FrameStore(m)
    fs.set_settings(keep_checked=True)
    pipe = Pipeline(m, household=Household(m), frames=fs)
    run_frames(pipe, monkeypatch, "living", [S(0, pets=["cat"])] * 3)
    e = next(x for x in m.events() if x["subject"] == "cat")
    fs.label(e["observation_id"], "living", "pet", "cat", "dog")
    mod = load_script()
    from vestibule.vlm import SceneResult
    sent = []

    async def fake(image, *, provenance, config, prompt):
        sent.append((provenance, config.model, "About this home" in prompt))
        return SceneResult(ok=True, scene=normalize({"pets": [{"kind": "cat"}]}))

    monkeypatch.setattr(mod, "describe", fake)
    Household(m).save_profile({"pets": [{"kind": "dog", "count": 1}]})
    args = argparse.Namespace(db=db, model=["m1"], context="both", max_side=768, camera=None, night_only=False)
    assert asyncio.run(mod.run(args)) == 0
    out = capsys.readouterr().out
    assert "1 checks on 1 frames" in out and "logged at the time" in out
    assert [s[0].value for s in sent] == ["home", "home"] and [s[2] for s in sent] == [True, False]
    lines = out.splitlines()
    i = next(n for n, l in enumerate(lines) if l.startswith("m1 · with household context"))
    assert "0/1 (0%)" in lines[i]            # the model alone still says cat
    assert "+ your fixes" in lines[i + 1] and "1/1 (100%)" in lines[i + 1]  # the one-dog rule fixes it
    res = list((tmp_path / ".vestibule" / "eval").glob("home-*.json"))
    assert len(res) == 1 and oct(res[0].stat().st_mode)[-3:] == "600"
    assert "logged at the time" in json.loads(res[0].read_text())
