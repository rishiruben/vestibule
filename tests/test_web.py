import io

from PIL import Image
from starlette.testclient import TestClient

from vestibule.bridge import Bridge
from vestibule.ingest import FrameOutcome, Pipeline
from vestibule.memory import Memory
from vestibule.scene import normalize
from vestibule.web import build_app


def jpeg(shade=120):
    buf = io.BytesIO(); Image.new("RGB", (160, 120), (shade, shade, shade)).save(buf, format="JPEG"); return buf.getvalue()


def make():
    m = Memory()
    m.add_camera("phone", "Phone", "gym")
    m.add_camera("living", "Living room cam", "living room")
    pipe = Pipeline(m)

    async def analyze(cid, data, ts):
        return pipe.process_scene(cid, normalize({"summary": "an empty gym", "people": 0}), ts)

    b = Bridge(pipe, analyze=analyze)
    return m, b, TestClient(build_app(b, start_bridge=False))


def test_frames_need_the_right_camera_token():
    m, b, c = make()
    tok = m.issue_ingest_token("phone")
    assert c.post("/api/cameras/phone/frame", content=jpeg()).status_code == 401
    assert c.post("/api/cameras/phone/frame", content=jpeg(), headers={"X-Camera-Token": "cam_bad"}).status_code == 401
    # A phone token can't push frames as another camera.
    assert c.post("/api/cameras/living/frame", content=jpeg(), headers={"X-Camera-Token": tok}).status_code == 401
    r = c.post("/api/cameras/phone/frame", content=jpeg(), headers={"X-Camera-Token": tok})
    assert r.status_code == 200 and r.json()["queued"] is True
    assert c.post("/api/cameras/phone/frame", content=b"", headers={"X-Camera-Token": tok}).status_code == 400


def test_same_ping_reuses_scene_after_first_description():
    import asyncio
    m, b, c = make()
    tok = m.issue_ingest_token("phone")
    h = {"X-Camera-Token": tok}
    assert c.post("/api/cameras/phone/same", headers=h).json() == {"reused": False}  # nothing described yet
    c.post("/api/cameras/phone/frame", content=jpeg(), headers=h)
    asyncio.run(b.process_next())
    assert c.post("/api/cameras/phone/same", headers=h).json() == {"reused": True}
    r = c.post("/api/cameras/phone/frame", content=jpeg(), headers=h).json()
    assert r["unchanged"] is True and r["last_summary"] == "an empty gym"


def test_status_and_pause_are_local_only_and_page_is_served():
    m, b, c = make()
    s = c.get("/api/status").json()
    assert s["paused"] is False and {x["camera"] for x in s["cameras"]} == {"phone", "living"}
    assert c.post("/api/pause").json() == {"paused": True}
    tok = m.issue_ingest_token("phone")
    assert c.post("/api/cameras/phone/frame", content=jpeg(), headers={"X-Camera-Token": tok}).json()["paused"]
    assert c.post("/api/resume").json() == {"paused": False}
    remote = TestClient(build_app(b, start_bridge=False), client=("192.168.1.77", 5000))
    assert remote.get("/api/status").status_code == 403 and remote.post("/api/pause").status_code == 403
    page = c.get("/cam")
    assert page.status_code == 200 and page.headers["cache-control"] == "no-store"
    assert remote.get("/cam").status_code == 200 and remote.get("/").status_code == 403


def test_every_page_runs_only_our_own_scripts():
    """What agents, documents and the model write is shown on these pages, so no inline script may run."""
    import re
    m, b, c = make()
    for path in ("/", "/signin", "/cam", "/workout"):
        r = c.get(path)
        csp = r.headers["content-security-policy"]
        assert "script-src 'self'" in csp and "'unsafe-eval'" not in csp and "frame-ancestors 'none'" in csp
        assert not re.search(r"<script(?![^>]*\bsrc=)|\son\w+=|https?://", r.text), path
        for src in re.findall(r'(?:src|href)="(/static/[^"]+)"', r.text):
            assert c.get(src).status_code == 200, src


def test_a_phone_camera_learns_its_name_and_nothing_else():
    m, b, c = make()
    tok = m.issue_ingest_token("phone")
    remote = TestClient(build_app(b, start_bridge=False), client=("192.168.1.77", 5000))
    assert remote.get("/api/cameras/phone/hello", headers={"X-Camera-Token": tok}).json() == {"name": m.camera("phone").name, "room": m.camera("phone").room}
    assert remote.get("/api/cameras/living/hello", headers={"X-Camera-Token": tok}).status_code == 401
    assert remote.get("/api/cameras/phone/hello").status_code == 401


def test_wake_and_audio_endpoints():
    m, b, c = make()
    tok = m.issue_ingest_token("phone")
    # Local wake works; remote requires camera token
    r1 = c.post("/api/cameras/phone/wake")
    assert r1.status_code == 200 and r1.json()["bursting"] is True

    remote = TestClient(build_app(b, start_bridge=False), client=("192.168.1.77", 5000))
    assert remote.post("/api/cameras/phone/wake").status_code == 401
    r2 = remote.post("/api/cameras/phone/wake", headers={"X-Camera-Token": tok})
    assert r2.status_code == 200 and r2.json()["bursting"] is True

    # JSON audio event + baby_crying auto-tagging
    a1 = c.post("/api/cameras/living/audio", json={"kind": "doorbell", "detail": "front door"})
    assert a1.status_code == 200 and a1.json()["kind"] == "doorbell"
    a2 = remote.post("/api/cameras/phone/audio", json={"kind": "baby_crying"}, headers={"X-Camera-Token": tok})
    assert a2.status_code == 200 and "children" in a2.json()["tags"]

    # Binary PCM-16 audio endpoint
    import math, struct
    pcm = struct.pack("<3200h", *[int(16000 * math.sin(2 * math.pi * 3100 * i / 16000)) for i in range(3200)])
    a3 = c.post("/api/cameras/phone/audio?sample_rate=16000", content=pcm,
                headers={"Content-Type": "application/octet-stream"})
    assert a3.status_code == 200 and a3.json()["kind"] == "smoke_alarm"


def test_bridge_delivers_watcher_webhooks():
    import asyncio, httpx
    from vestibule.boundaries import Boundaries
    from vestibule.watchers import Watcher, Watchers

    m = Memory()
    m.add_camera("porch", "Porch cam", "porch")
    b = Boundaries(m)
    ws = Watchers(m, boundaries=b)
    ws.save(Watcher("pkg", "Package alert", "item_appeared",
                    params={"subjects": ["package"]}, cooldown_s=0, webhook_url="http://127.0.0.1:9999/hook"))
    pipe = Pipeline(m, boundaries=b, watchers=ws, confirm_in=1)

    delivered = []

    def handler(req):
        delivered.append(req.read().decode())
        return httpx.Response(200)

    async def analyze(cid, data, ts):
        return pipe.process_scene(cid, normalize({"objects": [{"name": "package", "location": "step"}]}), ts)

    br = Bridge(pipe, analyze=analyze, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    br.submit("porch", jpeg())
    asyncio.run(br.process_next())
    assert asyncio.run(br.deliver_alerts()) == 1 and asyncio.run(br.deliver_alerts()) == 0   # once, not twice
    assert len(delivered) == 1 and "package" in delivered[0]


def test_sample_home_builds_all_features(tmp_path):
    import importlib.util
    from pathlib import Path
    from zoneinfo import ZoneInfo
    from vestibule.routines import routine_baseline, stitch_object_trail
    from vestibule.watchers import Watchers
    from vestibule.workouts import WorkoutStore
    from vestibule.frames import FrameStore

    spec = importlib.util.spec_from_file_location("sample_home", Path(__file__).resolve().parent.parent / "scripts" / "sample_home.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    mem = mod.build(tmp_path / "sample.db")
    assert len(Watchers(mem).list()) == 3
    assert len(Watchers(mem).alerts()) >= 1
    assert any(x["kind"] == "cross_room_move" for x in stitch_object_trail(mem, "keys"))
    rt = routine_baseline(mem, now=mod.evening(), tz=ZoneInfo("America/New_York"))
    assert len(rt["anomalies"]) >= 1
    assert mem.events(kinds=["sound_detected"])
    assert len(WorkoutStore(mem, FrameStore(mem, tmp_path / "sample.db-frames", key=mod.SAMPLE_KEY)).list()) == 1
