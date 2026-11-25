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
    assert page.status_code == 200 and "Vestibule Camera" in page.text and "synthetic" in page.text
    assert page.headers["cache-control"] == "no-store"
