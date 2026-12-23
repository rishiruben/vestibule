"""Saved key frames: encrypted, short-lived, resident-only, and never kept when a house rule applies."""
import asyncio
import io
import os
import stat
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from cryptography.fernet import Fernet
from PIL import Image
from starlette.testclient import TestClient

from vestibule.boundaries import Boundaries
from vestibule.bridge import Bridge
from vestibule.frames import FrameStore
from vestibule.household import Household
from vestibule.ingest import Pipeline
from vestibule.memory import Memory
from vestibule.policy import Policy
from vestibule.scene import normalize
from vestibule.web import build_app

TZ = ZoneInfo("America/New_York")
NOW = (datetime.now(timezone.utc) - timedelta(days=1)).replace(hour=15, minute=0, second=0, microsecond=0)
KEY = Fernet.generate_key()


def jpeg(color=(40, 120, 200)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (640, 360), color).save(out, format="JPEG")
    return out.getvalue()


def S(people=0, acts=(), pets=(), summary=""):
    return normalize({"summary": summary, "people": {"count": people, "activities": list(acts)},
                      "pets": [{"kind": k, "activity": "resting"} for k in pets]})


def store(tmp_path, m=None):
    m = m or Memory()
    return m, FrameStore(m, tmp_path / "frames", key=KEY)


def obs(m, cam="living", ts=NOW):
    return m.db.execute("INSERT INTO observations(ts, camera_id, summary, scene) VALUES (?,?,?,?)",
                        (ts.strftime("%Y-%m-%dT%H:%M:%SZ"), cam, "x", "{}")).lastrowid


def test_frames_are_encrypted_private_and_round_trip(tmp_path):
    m, fs = store(tmp_path)
    m.add_camera("living", "Living", "living room")
    o = obs(m)
    img = jpeg()
    assert fs.save(o, "living", NOW, img)
    files = list((tmp_path / "frames").glob("*.vbf"))
    assert len(files) == 1 and files[0].suffix == ".vbf" and len(files[0].stem) == 32
    raw = files[0].read_bytes()
    assert b"\xff\xd8" not in raw[:4] and b"JFIF" not in raw  # not a readable JPEG on disk
    assert stat.S_IMODE(os.stat(files[0]).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(tmp_path / "frames").st_mode) == 0o700
    assert fs.load(o) == img and fs.has(o)
    other = FrameStore(m, tmp_path / "frames", key=Fernet.generate_key())
    assert other.load(o) is None  # wrong key: unreadable


def test_retention_disable_and_delete_all(tmp_path):
    m, fs = store(tmp_path)
    m.add_camera("living", "Living", "living room")
    old, new = obs(m, ts=NOW - timedelta(days=5)), obs(m)
    fs.save(old, "living", NOW - timedelta(days=5), jpeg())
    fs.save(new, "living", NOW, jpeg())
    assert fs.load(old) is None  # past the 3-day default even before a purge runs
    fs.purge(NOW)
    assert not fs.has(old) and fs.has(new) and len(list((tmp_path / "frames").glob("*.vbf"))) == 1
    fs.set_settings(enabled=False)
    assert not fs.save(obs(m), "living", NOW, jpeg())
    assert fs.settings()["enabled"] is False and fs.settings()["saved"] == 1
    try:
        fs.set_settings(retention_days=90)
        raise AssertionError("90 days accepted")
    except ValueError:
        pass
    assert fs.delete_all() == 1 and not list((tmp_path / "frames").glob("*.vbf"))
    # deleting an observation (forget) drops its frame row; purge removes the orphaned file
    fs.set_settings(enabled=True)
    o = obs(m)
    fs.save(o, "living", NOW, jpeg())
    m.forget(observation_id=o)
    fs.purge(NOW)
    assert not list((tmp_path / "frames").glob("*.vbf"))


def test_key_lives_in_the_secrets_file(tmp_path, monkeypatch):
    monkeypatch.setenv("VESTIBULE_SECRETS", str(tmp_path / "s" / "secrets.json"))
    m = Memory()
    m.add_camera("living", "Living", "living room")
    fs = FrameStore(m)
    o = obs(m)
    fs.save(o, "living", NOW, jpeg())
    assert (tmp_path / "s" / "frames").is_dir()
    assert "VESTIBULE_FRAME_KEY" in (tmp_path / "s" / "secrets.json").read_text()
    assert FrameStore(m).load(o) == jpeg()  # a restart reads the same key


def pipeline(tmp_path):
    m = Memory()
    m.add_camera("living", "Living room cam", "living room")
    m.add_camera("bedroom", "Bedroom cam", "bedroom")
    b = Boundaries(m, TZ)
    fs = FrameStore(m, tmp_path / "frames", key=KEY)
    return m, b, fs, Pipeline(m, boundaries=b, household=Household(m), frames=fs)


def run_frames(pipe, monkeypatch, cam, scenes, start=NOW):
    from vestibule import ingest
    from vestibule.vlm import SceneResult
    it = iter(scenes)

    async def fake(image, *, provenance, config, prompt):
        return SceneResult(ok=True, scene=next(it))

    monkeypatch.setattr(ingest, "describe", fake)
    return [asyncio.run(pipe.process_frame(cam, jpeg(), start + timedelta(seconds=30 * i))) for i in range(len(scenes))]


def test_pipeline_keeps_one_frame_per_change_and_never_under_a_house_rule(tmp_path, monkeypatch):
    m, b, fs, pipe = pipeline(tmp_path)
    outs = run_frames(pipe, monkeypatch, "living", [S(1, ["reading"])] * 4)
    saved = [o for o in outs if o.frame_saved]
    assert len(saved) == 1 and fs.has(saved[0].observation_id)  # the frame where the change confirmed
    # Private room (the default rule covers bedrooms): events are recorded, frames are not
    outs = run_frames(pipe, monkeypatch, "bedroom", [S(1, ["sleeping"])] * 3)
    assert any(o.observation_id for o in outs) and not any(o.frame_saved for o in outs)
    # A content rule touched the moment (children): no frame, and not for its follow-up either
    outs = run_frames(pipe, monkeypatch, "living", [S(1, ["playing with a baby"], summary="parent holding a baby")] * 3
                      + [S(1, ["reading"])] * 4, start=NOW + timedelta(minutes=10))
    assert not any(o.frame_saved for o in outs[:3])
    assert not any(o.frame_saved and any("baby" in c.subject for c in o.changes) for o in outs)
    # Unchanged view (no model call, no image): the change still gets the last frame the model saw
    run_frames(pipe, monkeypatch, "living", [S(0)] * 4, start=NOW + timedelta(minutes=20))
    n = fs.settings()["saved"]
    for i in range(3):
        out = pipe.process_scene("living", S(0, pets=["dog"]), NOW + timedelta(minutes=30, seconds=10 * i))
    assert fs.settings()["saved"] == n + 1


def test_resident_api_serves_frames_locally_and_fixes_labels(tmp_path, monkeypatch):
    m, b, fs, pipe = pipeline(tmp_path)
    run_frames(pipe, monkeypatch, "living", [S(0, pets=["cat"])] * 3)
    app = build_app(Bridge(pipe), start_bridge=False, policy=Policy(m), boundaries=b, clock=lambda: NOW + timedelta(minutes=5))
    c = TestClient(app)
    cat = next(e for e in m.events() if e["subject"] == "cat")
    (ch,) = c.get(f"/api/changes?ids={cat['id']}").json()["changes"]
    ev = {"id": cat["id"], "frame": ch["picture"]}
    assert ch["fixable"] and ch["picture"] and c.get("/api/household").json()["profile"]["set"] is False
    r = c.get(f"/api/frames/{ev['frame']}")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg" and r.headers["cache-control"] == "no-store"
    # A page that rebinds its own domain to 127.0.0.1 arrives with the wrong Host
    assert c.get(f"/api/frames/{ev['frame']}", headers={"host": "evil.example:8080"}).status_code == 403
    assert c.get("/", headers={"host": "evil.example"}).status_code == 403
    assert c.get("/api/frames/999999").status_code == 404
    fixed = c.post(f"/api/events/{ev['id']}/correct", json={"right": "dog"}).json()
    assert fixed["right"] == "dog"
    assert not [e for e in m.events() if e["subject"] == "cat"]
    h = c.put("/api/household", json={"pets": [{"kind": "dog", "count": 1, "name": "Max"}],
                                       "cameras": {"living": {"in_view": "sofa"}}}).json()
    assert h["profile"]["set"] and h["corrections"][0]["right"] == "dog"
    assert {c_["id"]: c_["private"] for c_ in h["cameras"]} == {"bedroom": True, "living": False}
    assert c.put("/api/frames/settings", json={"retention_days": 7}).json()["frames"]["retention_days"] == 7
    assert c.post("/api/frames/delete-all").json()["deleted"] >= 1
    assert c.get(f"/api/frames/{ev['frame']}").status_code == 404
    other = m.events()[0]
    assert c.post(f"/api/events/{other['id']}/remove").json()["removed"] == 1


def test_agents_reach_frames_only_through_the_redactor():
    """One agent method reads the frame store (`picture`), and it only returns what redact() made.
    The MCP layer sends nothing but that method's output as an image."""
    import inspect
    import re
    from vestibule import agent_api, mcp_server
    api_src = inspect.getsource(agent_api)
    assert api_src.count("self.frames.load(") == 1
    picture_src = inspect.getsource(agent_api.AgentAPI.picture)
    assert "self.frames.load(" in picture_src
    assert re.findall(r'"_jpeg": ([\w.]+)', picture_src) == ["red.jpeg"]  # only the redactor's output
    mcp_src = inspect.getsource(mcp_server)
    assert "frames.load" not in mcp_src and mcp_src.count("Image(") == 1
    assert 'api.picture(current(), room)' in mcp_src


def test_another_database_never_deletes_the_homes_frames(tmp_path):
    """Regression: a second database pointed at the same folder (the test suite, a script) used to
    sweep away every frame it didn't know, leaving the home's events with broken pictures."""
    home, fs = store(tmp_path)
    home.add_camera("living", "Living", "living room")
    o = obs(home)
    assert fs.save(o, "living", NOW, jpeg())
    other = Memory()
    stranger = FrameStore(other, tmp_path / "frames", key=KEY)   # opening it runs a purge
    stranger.purge()
    assert stranger.delete_all() == 0
    assert fs.has(o) and fs.load(o) == jpeg()
    (tmp_path / "frames" / ("0" * 32 + ".vbf")).write_bytes(b"left behind")   # a file no event knows
    FrameStore(home, tmp_path / "frames", key=KEY).purge()                    # the owner still tidies its folder
    assert sorted(p.name for p in (tmp_path / "frames").glob("*.vbf")) == sorted(
        r["file"] for r in home.db.execute("SELECT file FROM frames"))


def test_an_event_only_offers_a_picture_that_can_be_shown(tmp_path):
    m, fs = store(tmp_path)
    m.add_camera("living", "Living", "living room")
    o = obs(m)
    fs.save(o, "living", NOW, jpeg())
    (f,) = (tmp_path / "frames").glob("*.vbf")
    f.unlink()                                  # the file went missing
    assert not fs.has(o) and fs.load(o) is None
    fs.purge()
    assert m.db.execute("SELECT COUNT(*) FROM frames").fetchone()[0] == 0   # the dead row is dropped
    o2 = obs(m, ts=NOW - timedelta(days=10))
    fs.save(o2, "living", NOW - timedelta(days=10), jpeg())
    assert not fs.has(o2)                       # past retention, even before the hourly purge runs
