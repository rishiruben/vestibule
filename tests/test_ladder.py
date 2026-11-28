import asyncio
import io
import json
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx
import pytest
from cryptography.fernet import Fernet
from PIL import Image
from starlette.testclient import TestClient

from vestibule.boundaries import Boundaries
from vestibule.bridge import Bridge
from vestibule.frames import FrameStore
from vestibule.household import Household
from vestibule.ingest import Pipeline
from vestibule.ladder import benchmark_models, discover_local_models
from vestibule.memory import Memory
from vestibule.policy import Policy
from vestibule.privacy import PrivacyError, Provenance
from vestibule.scene import normalize
from vestibule.vlm import SceneResult, VLMConfig, describe_tiered, should_escalate
from vestibule.web import build_app

TZ = ZoneInfo("America/New_York")
NOW = (datetime.now(timezone.utc) - timedelta(days=1)).replace(hour=18, minute=0, second=0, microsecond=0)


def make_jpeg(color=(120, 180, 120)):
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color).save(buf, format="JPEG")
    return buf.getvalue()


def test_should_escalate_rules():
    bright = SceneResult(True, normalize({"summary": "keys on table", "lighting": "bright",
                                          "objects": [{"name": "keys", "location": "table"}]}))
    assert should_escalate(bright) is None
    assert should_escalate(bright, watch_items=["keys"]) == "watch_match"
    assert should_escalate(SceneResult(False, error="bad json")) == "parse_failed"
    dim = SceneResult(True, normalize({"summary": "dog", "lighting": "dim"}))
    assert should_escalate(dim) == "low_light"
    assert should_escalate(dim, escalate_on_dim=False) is None
    # Grayscale IR image triggers is_night even if model guessed bright
    assert should_escalate(bright, image=make_jpeg((100, 100, 100))) == "low_light"


def test_describe_tiered_escalates_and_enforces_local_url():
    calls = []

    def handler(req):
        body = json.loads(req.read().decode())
        calls.append(body["model"])
        if body["model"] == "small-2b":
            return httpx.Response(200, json={"model": "small-2b", "choices": [{"message": {"content": json.dumps({
                "summary": "dark room", "lighting": "dim", "pets": [{"kind": "cat"}]})}}]})
        return httpx.Response(200, json={"model": "big-8b", "choices": [{"message": {"content": json.dumps({
            "summary": "dog sleeping", "lighting": "dim", "pets": [{"kind": "dog"}]})}}]})

    cfg = VLMConfig(base_url="http://127.0.0.1:13305/v1", model="small-2b", escalation_model="big-8b")
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    res = asyncio.run(describe_tiered(make_jpeg((120, 180, 120)), provenance=Provenance.HOME,
                                      config=cfg, client=client))
    assert calls == ["small-2b", "big-8b"]
    assert res.ok and res.escalated and res.escalation_reason == "low_light"
    assert res.scene.pets[0].kind == "dog"

    # Public escalation URL is refused before any network call
    bad_cfg = VLMConfig(base_url="http://127.0.0.1:13305/v1", model="small-2b",
                        escalation_model="big-8b", escalation_base_url="https://api.example.com/v1")
    with pytest.raises(PrivacyError):
        asyncio.run(describe_tiered(make_jpeg((100, 100, 100)), provenance=Provenance.HOME,
                                    config=bad_cfg, client=client))

    # Graceful fallback to small-2b result if escalation server errors
    def fail_big(req):
        body = json.loads(req.read().decode())
        if body["model"] == "big-8b":
            return httpx.Response(500)
        return httpx.Response(200, json={"model": "small-2b", "choices": [{"message": {"content": json.dumps({
            "summary": "dim room", "lighting": "dim", "pets": [{"kind": "cat"}]})}}]})

    res_fb = asyncio.run(describe_tiered(make_jpeg((120, 180, 120)), provenance=Provenance.HOME,
                                         config=cfg, client=httpx.AsyncClient(transport=httpx.MockTransport(fail_big))))
    assert res_fb.ok and not res_fb.escalated and res_fb.model == "small-2b"


def test_discover_and_benchmark_models_and_resident_routes(tmp_path, monkeypatch):
    def handler(req):
        if req.url.path.endswith("/api/v1/models"):
            return httpx.Response(200, json={"data": [{"id": "small-2b", "downloaded": True},
                                                      {"id": "big-8b", "downloaded": True}]})
        body = json.loads(req.read().decode())
        pet = "cat" if body["model"] == "small-2b" else "dog"
        return httpx.Response(200, json={"model": body["model"], "choices": [{"message": {"content": json.dumps({
            "summary": f"a {pet}", "pets": [{"kind": pet}]})}}]})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    mods = asyncio.run(discover_local_models("http://127.0.0.1:13305/v1", client=client))
    assert [m["id"] for m in mods] == ["small-2b", "big-8b"]
    with pytest.raises(PrivacyError):
        asyncio.run(discover_local_models("https://example.com/v1", client=client))

    m = Memory()
    m.add_camera("living", "Living cam", "living room")
    frames = FrameStore(m, tmp_path / "frames", key=Fernet.generate_key())
    b = Boundaries(m, TZ)
    pipe = Pipeline(m, vlm=VLMConfig(base_url="http://127.0.0.1:13305/v1", model="small-2b",
                                     escalation_model="big-8b"), boundaries=b, frames=frames)
    img = make_jpeg()
    for _ in range(2):
        out = pipe.process_scene("living", normalize({"pets": [{"kind": "cat"}]}), NOW, image=img)
    frames.label(out.observation_id, "living", "pet", "cat", "dog", now=NOW)

    bench = asyncio.run(benchmark_models(frames, ["small-2b", "big-8b"],
                                         base_url="http://127.0.0.1:13305/v1", client=client))
    assert bench["frames"] == 1
    assert bench["results"][0]["model"] == "big-8b" and bench["results"][0]["accuracy"] == 1.0
    assert bench["results"][1]["model"] == "small-2b" and bench["results"][1]["accuracy"] == 0.0

    import vestibule.ladder as ladder_mod
    monkeypatch.setattr(ladder_mod, "discover_local_models", lambda *a, **k: asyncio.sleep(0, result=mods))
    monkeypatch.setattr(ladder_mod, "benchmark_models", lambda *a, **k: asyncio.sleep(0, result=bench))
    c = TestClient(build_app(Bridge(pipe), start_bridge=False, policy=Policy(m), boundaries=b, clock=lambda: NOW))
    r1 = c.get("/api/ladder")
    assert r1.status_code == 200 and r1.json()["escalation_model"] == "big-8b"
    r2 = c.post("/api/ladder/run", json={"models": ["small-2b", "big-8b"]})
    assert r2.status_code == 200 and r2.json()["results"][0]["model"] == "big-8b"
