"""Redacted pictures: off by default, people blurred locally, held back whenever there's doubt."""
import asyncio
import io
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from cryptography.fernet import Fernet
from PIL import Image, ImageChops, ImageStat
from starlette.testclient import TestClient

from vestibule.agent_api import AgentAPI
from vestibule.boundaries import Boundaries
from vestibule.bridge import Bridge
from vestibule.frames import FrameStore
from vestibule.household import Household
from vestibule.ingest import Pipeline
from vestibule.memory import Memory
from vestibule.policy import Policy
from vestibule.redact_image import Detector, ImageSharing, blur_regions, redact, valid_masks
from vestibule.scene import normalize
from vestibule.web import build_app

TZ = ZoneInfo("America/New_York")
NOW = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=30)
ROOT = Path(__file__).resolve().parents[1]


def jpeg(color=(200, 180, 150), w=640, h=360) -> bytes:
    im = Image.new("RGB", (w, h), color)
    for x in range(0, w, 20):  # stripes: something for the blur to destroy
        im.paste((20, 20, 20), (x, 0, x + 6, h))
    out = io.BytesIO()
    im.save(out, "JPEG", quality=95, exif=Image.Exif())
    return out.getvalue()


class FakeDetector:
    """Stands in for the ONNX models: finds whatever boxes it was given."""
    available = True
    error = ""

    def __init__(self, people=(), faces=()):
        self._p, self._f = list(people), list(faces)

    def people(self, im):
        return [(b, 0.9) for b in self._p]

    def faces(self, im):
        return [(b, 0.9) for b in self._f]


def S(people=0, acts=(), summary=""):
    return normalize({"summary": summary, "people": {"count": people, "activities": list(acts)}})


# ---------------------------------------------------------------------------- the redactor itself

def test_people_and_masks_are_blurred_and_the_rest_is_left_alone():
    r = redact(jpeg(), FakeDetector(people=[(100, 50, 200, 300)]), expected_people=1, masks=[[0.8, 0.0, 1.0, 0.3]])
    assert r.ok and r.people_found == 1 and r.masks == 1
    out = Image.open(io.BytesIO(r.jpeg)).convert("L")
    src = Image.open(io.BytesIO(jpeg())).convert("L")
    # Inside the person box the stripes are gone (low variance); outside they're intact
    assert ImageStat.Stat(out.crop((120, 80, 180, 260))).stddev[0] < 12
    assert ImageStat.Stat(out.crop((330, 80, 480, 260))).stddev[0] > 40
    assert ImageStat.Stat(out.crop((540, 10, 630, 90))).stddev[0] < 12  # the privacy mask
    assert ImageStat.Stat(ImageChops.difference(out.crop((330, 80, 480, 260)), src.crop((330, 80, 480, 260)))).mean[0] < 8
    assert not Image.open(io.BytesIO(r.jpeg)).getexif()  # a fresh JPEG: no camera metadata


def test_it_fails_closed():
    assert not redact(jpeg(), None).ok
    off = FakeDetector(); off.available, off.error = False, "detector models missing"
    assert redact(jpeg(), off).reason == "detector models missing"
    assert not redact(b"not a jpeg", FakeDetector()).ok
    assert "too dark" in redact(jpeg((5, 5, 5)), FakeDetector()).reason
    # The scene model counted two people but only one could be located: someone might be unblurred
    r = redact(jpeg(), FakeDetector(people=[(0, 0, 50, 50)]), expected_people=2)
    assert not r.ok and "2 people" in r.reason and r.jpeg == b""


def test_detector_without_models_says_how_to_fix_it(tmp_path):
    d = Detector(tmp_path)
    assert not d.available and ("vestibule models" in d.error or "OpenCV" in d.error)


def test_mask_validation():
    assert valid_masks([[0.1, 0.1, 0.5, 0.5], [-0.2, -1, 0.5, 0.5], "junk", [0.3, 0.3, 0.3, 0.9]]) == \
        [[0.1, 0.1, 0.5, 0.5], [0.0, 0.0, 0.5, 0.5]]


def test_blur_ignores_degenerate_boxes():
    im = Image.open(io.BytesIO(jpeg()))
    assert blur_regions(im, [(5, 5, 6, 6)]).tobytes() == im.convert("RGB").tobytes()


# ---------------------------------------------------------------------------- what agents get

@pytest.fixture
def home(tmp_path, monkeypatch):
    m = Memory()
    m.add_camera("living", "Living room cam", "living room")
    m.add_camera("bedroom", "Bedroom cam", "bedroom")
    b = Boundaries(m, TZ)  # recommended house rules on: bedrooms private, children never shared
    fs = FrameStore(m, tmp_path / "frames", key=Fernet.generate_key())
    fs.set_settings(enabled=True)
    pipe = Pipeline(m, boundaries=b, household=Household(m), frames=fs)
    from vestibule import ingest
    from vestibule.vlm import SceneResult

    def feed(cam, scenes, start):
        it = iter(scenes)

        async def fake(image, *, provenance, config, prompt):
            return SceneResult(ok=True, scene=next(it))
        monkeypatch.setattr(ingest, "describe", fake)
        return [asyncio.run(pipe.process_frame(cam, jpeg(), start + timedelta(seconds=30 * i)))
                for i in range(len(scenes))]

    pol = Policy(m)
    pics = ImageSharing(m)
    api = AgentAPI(m, pol, clock=lambda: NOW + timedelta(minutes=5), tz=TZ, boundaries=b, frames=fs,
                   pictures=pics, detector=FakeDetector(people=[(100, 50, 200, 300)]))
    return m, pol, pics, api, feed, fs


def test_pictures_are_off_until_the_resident_turns_them_on(home):
    m, pol, pics, api, feed, _ = home
    feed("living", [S(1, ["reading"])] * 3, NOW)
    g, _ = pol.add_grant("Hermes", kinds=["presence", "activities"], detail="full", now=NOW)
    r = api.picture(g, "living room")
    assert not r["ok"] and "Not shared with you: pictures" in r["error"]
    pics.set_cameras(g.id, ["living"])
    r = api.picture(g, "living room")
    assert r["ok"] and r["picture"]["blurred"]["people"] == 1 and r["_jpeg"][:2] == b"\xff\xd8"
    assert r["picture"]["room"] == "living room"
    audit = pol.audit(g.id, limit=5)
    assert audit[0]["tool"] == "picture" and "1 people blurred" in audit[0]["reason"]


def test_summary_agents_never_get_pictures(home):
    m, pol, pics, api, feed, _ = home
    feed("living", [S(1, ["reading"])] * 3, NOW)
    g, _ = pol.add_grant("Cloud", kinds=["presence"], detail="summary", now=NOW)
    pics.set_cameras(g.id, ["living"])
    r = api.picture(g, "living room")
    assert not r["ok"] and "'full' detail" in r["error"]


def test_private_rooms_look_like_rooms_without_a_camera(home):
    m, pol, pics, api, feed, _ = home
    feed("bedroom", [S(1, ["sleeping"])] * 3, NOW)
    g, _ = pol.add_grant("Hermes", kinds=["presence"], detail="full", now=NOW)
    pics.set_cameras(g.id, ["living", "bedroom"])
    assert api.picture(g, "bedroom")["error"] == api.picture(g, "garage")["error"].replace("garage", "bedroom")


def test_a_moment_a_house_rule_touched_is_held_back(home):
    m, pol, pics, api, feed, fs = home
    feed("living", [S(1, ["reading"])] * 3, NOW)
    g, _ = pol.add_grant("Hermes", kinds=["presence", "activities"], detail="full", now=NOW)
    pics.set_cameras(g.id, ["living"])
    assert api.picture(g, "living room")["ok"] and api.picture(g, "living room")["picture"]
    # The resident un-hides nothing, but suppose a frame was saved for a moment a rule now covers:
    # the check runs again at send time, so a new rule applies to old pictures too.
    oid = m.db.execute("SELECT observation_id FROM frames ORDER BY ts DESC LIMIT 1").fetchone()[0]
    m.db.execute("UPDATE events SET tags=? WHERE observation_id=?", (json.dumps(["children"]), oid))
    m.db.commit()
    r = api.picture(g, "living room")
    assert r["ok"] and r["picture"] is None and "_jpeg" not in r
    assert "house rule" in pol.audit(g.id, limit=1)[0]["reason"]


def test_doubt_about_people_holds_the_picture_back(home):
    m, pol, pics, api, feed, _ = home
    feed("living", [S(2, ["watching tv"])] * 3, NOW)  # two people, the detector finds one
    g, _ = pol.add_grant("Hermes", kinds=["presence"], detail="full", now=NOW)
    pics.set_cameras(g.id, ["living"])
    r = api.picture(g, "living room")
    assert r["picture"] is None and "2 people" not in json.dumps(r)  # the agent isn't told why
    assert "2 people" in pol.audit(g.id, limit=1)[0]["reason"]  # the resident is


def test_history_window_applies_to_pictures(home):
    m, pol, pics, api, feed, _ = home
    feed("living", [S(1, ["reading"])] * 3, NOW - timedelta(hours=5))
    g, _ = pol.add_grant("Hermes", kinds=["presence"], detail="full", history_hours=1, now=NOW)
    pics.set_cameras(g.id, ["living"])
    r = api.picture(g, "living room")
    assert r["ok"] and r["picture"] is None


def test_resident_routes(home):
    m, pol, pics, api, feed, fs = home
    outs = feed("living", [S(1, ["reading"])] * 3, NOW)
    oid = next(o.observation_id for o in outs if o.frame_saved)
    g, _ = pol.add_grant("Hermes", kinds=["presence"], detail="full", now=NOW)
    s, _ = pol.add_grant("Summary agent", kinds=["presence"], detail="summary", now=NOW)
    pipe = Pipeline(m, boundaries=Boundaries(m, TZ), household=Household(m), frames=fs)
    c = TestClient(build_app(Bridge(pipe), boundaries=Boundaries(m, TZ), policy=pol))
    assert c.put(f"/api/agents/{g.id}/pictures", json={"cameras": ["living"]}).json()["picture_cameras"] == ["living"]
    assert c.put(f"/api/agents/{s.id}/pictures", json={"cameras": ["living"]}).status_code == 400
    assert c.put(f"/api/agents/{g.id}/pictures", json={"cameras": ["nope"]}).status_code == 400
    agents = {a["id"]: a for a in c.get("/api/agents").json()["agents"]}
    assert agents[g.id]["picture_cameras"] == ["living"] and agents[s.id]["picture_cameras"] == []
    assert c.put("/api/cameras/living/privacy-masks", json={"masks": [[0, 0, 0.2, 0.2], "x"]}).json()["masks"] == [[0, 0, 0.2, 0.2]]
    assert c.get("/api/cameras/living/privacy-masks").json()["masks"] == [[0, 0, 0.2, 0.2]]
    # Preview: no detector models in the test home, so it says so instead of showing an unblurred picture
    r = c.get(f"/api/frames/{oid}/redacted")
    assert r.status_code == 422 and not r.json()["shared"]


def test_mcp_tool_sends_an_image_only_when_allowed(home):
    from vestibule.mcp_server import build_server
    m, pol, pics, api, feed, _ = home
    feed("living", [S(1, ["reading"])] * 3, NOW)
    g, token = pol.add_grant("Hermes", kinds=["presence"], detail="full", now=NOW)
    server = build_server(m, pol, stdio_token=token, api=api)
    out = asyncio.run(server.call_tool("see_room", {"room": "living room"}))
    blocks = out[0] if isinstance(out, tuple) else out
    assert [b.type for b in blocks] == ["text"] and "Not shared with you: pictures" in blocks[0].text
    pics.set_cameras(g.id, ["living"])
    out = asyncio.run(server.call_tool("see_room", {"room": "living room"}))
    blocks = out[0] if isinstance(out, tuple) else out
    assert [b.type for b in blocks] == ["text", "image"] and blocks[1].mimeType == "image/jpeg"
    assert "_jpeg" not in blocks[0].text and json.loads(blocks[0].text)["picture"]["blurred"]["people"] == 1


# ---------------------------------------------------------------------------- the real detectors

MODELS = Path(os.environ.get("VESTIBULE_TEST_MODELS", "/nonexistent"))


@pytest.mark.skipif(not (MODELS / "face_detection_yunet_2023mar.onnx").exists(),
                    reason="set VESTIBULE_TEST_MODELS to a folder with the detector models")
def test_real_detectors_find_and_blur_a_person():
    from vestibule.vlm import prepare_image
    d = Detector(MODELS)
    assert d.available, d.error
    img = prepare_image((ROOT / "eval" / "images" / "kitchen_stirring.jpg").read_bytes(), 768)
    r = redact(img, d, expected_people=1)
    assert r.ok and r.people_found >= 1 and r.faces_found >= 1
    empty = prepare_image((ROOT / "eval" / "images" / "living_room_lr1.jpg").read_bytes(), 768)
    assert redact(empty, d).people_found == 0
