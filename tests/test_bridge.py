import asyncio
import io
import time
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from PIL import Image, ImageDraw

from vestibule.bridge import Bridge, frame_diff, redact, thumbnail
from vestibule.ingest import FrameOutcome, Pipeline
from vestibule.memory import Memory
from vestibule.privacy import PrivacyError
from vestibule.scene import normalize

T0 = datetime(2026, 11, 23, 12, 0, tzinfo=timezone.utc)


def jpeg(person=False, shade=120, w=320, h=240) -> bytes:
    im = Image.new("RGB", (w, h), (shade, shade, shade))
    if person:
        ImageDraw.Draw(im).rectangle([120, 60, 200, 230], fill=(20, 20, 200))
    buf = io.BytesIO(); im.save(buf, format="JPEG"); return buf.getvalue()


def fake_analyzer(pipe, calls, delay=0.0):
    """Stands in for the VLM: a blue box in the frame = one person reading."""
    async def analyze(cid, data, ts):
        calls.append((cid, ts))
        if delay:
            await asyncio.sleep(delay)
        with Image.open(io.BytesIO(data)) as im:
            r, g, b = im.convert("RGB").getpixel((160, 150))
        person = b > 150 and r < 80
        scene = normalize({"summary": "someone reading" if person else "empty room",
                           "people": {"count": int(person), "activities": ["reading"] if person else []}})
        return pipe.process_scene(cid, scene, ts)
    return analyze


@pytest.fixture
def setup():
    m = Memory()
    m.add_camera("living", "Living room cam", "living room")
    m.add_camera("phone", "Phone", "gym")
    pipe = Pipeline(m)
    calls = []
    b = Bridge(pipe, analyze=fake_analyzer(pipe, calls))
    return m, pipe, b, calls


def test_thumbnail_and_diff():
    a, b = thumbnail(jpeg()), thumbnail(jpeg(shade=122))
    assert len(a) == 64 * 48 and frame_diff(a, b) < 3
    assert frame_diff(a, thumbnail(jpeg(person=True))) > 6
    assert frame_diff(None, a) == 255


def test_unchanged_frames_reuse_the_scene_without_model_calls(setup):
    m, _, b, calls = setup
    t = T0
    assert b.submit("living", jpeg(person=True), t)["queued"]
    asyncio.run(b.process_next())
    for i in range(1, 6):
        r = b.submit("living", jpeg(person=True), t + timedelta(seconds=30 * i))
        assert r["unchanged"] and not r["queued"]
    assert len(calls) == 1
    st = b.stat("living")
    assert (st.polled, st.sent, st.unchanged) == (6, 1, 5)
    # The person arrived and was confirmed from reused scenes alone.
    assert [e["kind"] for e in m.events()] == ["arrived", "activity_started"]
    # They leave: one model call, then static empty frames confirm the departure.
    b.submit("living", jpeg(), t + timedelta(minutes=5)); asyncio.run(b.process_next())
    for i in range(1, 4):
        b.submit("living", jpeg(), t + timedelta(minutes=5, seconds=30 * i))
    assert len(calls) == 2 and [e["kind"] for e in m.events()][-1] == "left"


def test_latest_frame_wins_and_round_robin(setup):
    _, _, b, calls = setup
    b.submit("living", jpeg(), T0)
    b.submit("living", jpeg(person=True), T0 + timedelta(seconds=1))   # replaces the first
    b.submit("phone", jpeg(), T0 + timedelta(seconds=2))
    assert b.stat("living").dropped == 1
    asyncio.run(b.process_next()); asyncio.run(b.process_next())
    assert [c for c, _ in calls] == ["living", "phone"]
    assert calls[0][1] == T0 + timedelta(seconds=1)  # the newer frame was the one described
    assert asyncio.run(b.process_next()) is None


def test_slow_model_never_builds_a_backlog():
    m = Memory(); m.add_camera("cam", "Cam", "porch")
    pipe = Pipeline(m); calls = []
    b = Bridge(pipe, analyze=fake_analyzer(pipe, calls, delay=0.2))

    async def go():
        b.start()
        start = time.monotonic()
        for i in range(20):  # 20 changing frames in ~1 s while each model call takes 0.2 s
            b.submit("cam", jpeg(person=i % 2 == 0, shade=60 + i * 8), T0 + timedelta(seconds=i))
            await asyncio.sleep(0.05)
        took = time.monotonic() - start
        await asyncio.sleep(0.5)
        await b.stop()
        return took

    took = asyncio.run(go())
    st = b.stat("cam")
    # One model call at a time: no more frames are sent than calls fit in the time it took, plus the newest frame
    # still waiting in its slot when the frames stop (7 on an idle machine, more on a busy one). Everything else is
    # dropped rather than queued.
    fit = int(took / 0.2) + 2
    assert st.sent + st.dropped + st.unchanged == 20 and st.sent <= fit and st.dropped >= 20 - fit - st.unchanged
    assert not b._slot  # nothing left queued


def test_pause_and_disabled_camera(setup):
    m, _, b, calls = setup
    b.paused = True
    assert b.submit("living", jpeg(), T0)["paused"]
    b.paused = False
    m.set_enabled("living", False)
    assert b.submit("living", jpeg(), T0)["paused"] and calls == []


def test_privacy_error_stops_the_bridge(setup):
    _, _, b, _ = setup

    async def leaky(cid, data, ts):
        raise PrivacyError("Refused: home frames may only go to a local model")

    b.analyze = leaky
    b.submit("living", jpeg(), T0)
    with pytest.raises(PrivacyError):
        asyncio.run(b.process_next())
    assert b.paused and "local model" in b.stat("living").last_error


def test_snapshot_polling_local_only_and_secrets_redacted(setup, monkeypatch):
    m, _, b, _ = setup
    seen = {}

    def handler(req):
        seen["auth"] = req.headers.get("authorization", "")
        if "fail" in str(req.url):
            return httpx.Response(500)
        return httpx.Response(200, content=jpeg(), headers={"content-type": "image/jpeg"})

    b.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setenv("VESTIBULE_CAM_PORCH_USER", "vestibule")
    monkeypatch.setenv("VESTIBULE_CAM_PORCH_PASSWORD", "s3cret-pw")
    src = m.set_source("living", "snapshot", url="http://192.168.1.50/shot.jpg", secret_env="VESTIBULE_CAM_PORCH")
    assert asyncio.run(b.poll_once(src))["queued"] and seen["auth"].startswith("Basic ")
    src = m.set_source("living", "snapshot", url="http://192.168.1.50/fail", secret_env="VESTIBULE_CAM_PORCH")
    asyncio.run(b.poll_once(src))
    err = b.stat("living").last_error
    assert err == "snapshot failed: the camera returned HTTP 500" and "s3cret-pw" not in err
    assert "s3cret-pw" not in str(b.status())
    src = m.set_source("living", "snapshot", url="http://cams.example.com/shot.jpg")
    assert "loopback/LAN" in asyncio.run(b.poll_once(src))["error"]
    assert redact("x?user=a&password=hunter2&rs=1", []) == "x?user=a&password=***&rs=1"


def test_reolink_over_port_9000_login_errors_and_privacy_mode(setup, monkeypatch):
    m, _, b, _ = setup
    monkeypatch.setenv("VESTIBULE_CAM_R_USER", "vestibule")
    monkeypatch.setenv("VESTIBULE_CAM_R_PASSWORD", "pw-9000")
    state = {"mode": "ok", "calls": []}

    async def fake(host, user, pwd, camera_id):
        state["calls"].append((host, user, camera_id))
        if state["mode"] == "login":
            raise RuntimeError(f"Login failed for user {user} with password {pwd}")
        if state["mode"] == "privacy":
            return None
        return jpeg()

    b.reolink_snapshot = fake
    src = m.set_source("living", "reolink", url="http://192.168.1.45", secret_env="VESTIBULE_CAM_R")
    ok = asyncio.run(b.test_camera(src))
    assert ok["ok"] and ok["resolution"] == "320x240" and state["calls"][-1] == ("192.168.1.45", "vestibule", "living")
    assert asyncio.run(b.poll_once(src))["queued"]
    state["mode"] = "login"
    bad = asyncio.run(b.test_camera(src))
    assert bad == {"ok": False, "error": "the camera refused the username or password", "seconds": bad["seconds"]}
    # Same wrong password again: Vestibule backs off instead of risking an account lockout.
    n = len(state["calls"])
    again = asyncio.run(b.test_camera(src))
    assert "waiting" in again["error"] and len(state["calls"]) == n
    monkeypatch.setenv("VESTIBULE_CAM_R_PASSWORD", "pw-new")        # a new password retries at once
    state["mode"] = "privacy"
    r = asyncio.run(b.poll_once(src))
    assert r["privacy_mode"] and b.stat("living").blocked == 1 and b.stat("living").last_error == ""
    assert "privacy mode" in asyncio.run(b.test_camera(src))["error"]
    monkeypatch.delenv("VESTIBULE_CAM_R_PASSWORD")
    assert "camera secret living" in asyncio.run(b.test_camera(src))["error"]


def test_reolink_silent_login_rejection_is_explained(setup, monkeypatch):
    m, _, b, _ = setup
    monkeypatch.setenv("VESTIBULE_CAM_S_USER", "vestibule")
    monkeypatch.setenv("VESTIBULE_CAM_S_PASSWORD", "wrong")

    async def hang(host, user, pwd, camera_id):
        await asyncio.sleep(60)

    b.reolink_snapshot = hang
    src = m.set_source("living", "reolink", url="http://192.168.1.45", secret_env="VESTIBULE_CAM_S")
    import vestibule.bridge as bridge_mod
    real_wait_for = asyncio.wait_for
    monkeypatch.setattr(bridge_mod.asyncio, "wait_for", lambda aw, timeout: real_wait_for(aw, 0.05))
    r = asyncio.run(b.test_camera(src))
    assert "didn't accept the login" in r["error"] and "living" in b._login_failed


def test_camera_source_validation_and_ingest_tokens(setup):
    m, *_ = setup
    with pytest.raises(ValueError):
        m.set_source("living", "rtsp", url="rtsp://x")
    with pytest.raises(ValueError):
        m.set_source("living", "snapshot")  # needs a url
    with pytest.raises(ValueError):
        m.set_source("living", "snapshot", url="http://192.168.1.5/shot.jpg", secret_env="lower-case")
    tok = m.issue_ingest_token("phone")
    assert m.check_ingest_token("phone", tok) and not m.check_ingest_token("living", tok)
    assert not m.check_ingest_token("phone", "cam_wrong") and tok not in str(m.db.execute("SELECT * FROM cameras").fetchall())


def test_secrets_file(tmp_path, monkeypatch):
    import os, stat
    from vestibule import secrets
    monkeypatch.setenv("VESTIBULE_SECRETS", str(tmp_path / "s" / "secrets.json"))
    monkeypatch.delenv("VESTIBULE_CAM_X_USER", raising=False)
    monkeypatch.delenv("VESTIBULE_CAM_X_PASSWORD", raising=False)
    p = secrets.put("VESTIBULE_CAM_X", "vestibule", "pw-123")
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o600 and stat.S_IMODE(os.stat(p.parent).st_mode) == 0o700
    assert secrets.get("VESTIBULE_CAM_X") == ("vestibule", "pw-123") and secrets.has("VESTIBULE_CAM_X")
    monkeypatch.setenv("VESTIBULE_CAM_X_USER", "env-user")   # environment wins over the file
    monkeypatch.setenv("VESTIBULE_CAM_X_PASSWORD", "env-pw")
    assert secrets.get("VESTIBULE_CAM_X") == ("env-user", "env-pw")


def test_adaptive_polling_burst_and_heartbeat_behavior():
    now = [1000.0]
    m = Memory()
    m.add_camera("porch", "Porch cam", "porch")
    src = m.set_source("porch", "snapshot", url="http://192.168.1.50/shot.jpg", poll_s=30.0)
    pipe = Pipeline(m)
    calls = []
    b = Bridge(pipe, analyze=fake_analyzer(pipe, calls), burst_poll_s=3.0, burst_window_s=18.0,
               heartbeat_s=300.0, monotonic=lambda: now[0])

    assert b.next_poll_delay(src) == 30.0 and not b.is_bursting("porch")
    r = b.submit("porch", jpeg(person=True), T0)
    assert r["queued"] and r["bursting"]
    assert b.is_bursting("porch") and b.stat("porch").bursts == 1
    assert b.next_poll_delay(src) == 3.0
    cam_status = next(x for x in b.status()["cameras"] if x["camera"] == "porch")
    assert cam_status["bursting"] is True and cam_status["effective_poll_s"] == 3.0 and cam_status["bursts"] == 1

    asyncio.run(b.process_next())
    # Advance past burst window: returns to idle poll_s.
    now[0] += 19.0
    assert not b.is_bursting("porch") and b.next_poll_delay(src) == 30.0

    # Heartbeat-only refresh (stale > 300s, diff == 0) queues a frame without triggering a burst.
    now[0] += 305.0
    hb = b.submit("porch", jpeg(person=True), T0 + timedelta(minutes=6))
    assert hb["queued"] and not hb["bursting"]
    assert not b.is_bursting("porch") and b.stat("porch").bursts == 1


def test_adaptive_polling_floor_and_disabled_flag():
    now = [1000.0]
    m = Memory()
    m.add_camera("porch", "Porch cam", "porch")
    src = m.set_source("porch", "snapshot", url="http://192.168.1.50/shot.jpg", poll_s=2.0)
    pipe = Pipeline(m)
    b = Bridge(pipe, burst_poll_s=3.0, burst_window_s=15.0, monotonic=lambda: now[0])
    b.trigger_burst("porch")
    assert b.next_poll_delay(src) == 2.0  # never slows down a faster-configured camera

    b_off = Bridge(pipe, burst_poll_s=3.0, burst_window_s=15.0, adaptive_polling=False, monotonic=lambda: now[0])
    b_off.trigger_burst("porch")
    assert not b_off.is_bursting("porch") and b_off.next_poll_delay(src) == 2.0 and b_off.stat("porch").bursts == 0


def test_adaptive_polling_error_and_privacy_clear_burst(monkeypatch):
    now = [1000.0]
    m = Memory()
    m.add_camera("porch", "Porch cam", "porch")
    src = m.set_source("porch", "reolink", url="http://192.168.1.45", secret_env="VESTIBULE_CAM_B")
    monkeypatch.setenv("VESTIBULE_CAM_B_USER", "vestibule")
    monkeypatch.setenv("VESTIBULE_CAM_B_PASSWORD", "pw")
    pipe = Pipeline(m)
    b = Bridge(pipe, burst_poll_s=3.0, burst_window_s=18.0, monotonic=lambda: now[0])

    mode = ["ok"]

    async def fake_reolink(host, user, pwd, cid):
        if mode[0] == "privacy":
            return None
        if mode[0] == "error":
            raise RuntimeError("network hiccup")
        return jpeg(person=True)

    b.reolink_snapshot = fake_reolink
    b.trigger_burst("porch")
    assert b.next_poll_delay(src) == 3.0
    mode[0] = "privacy"
    asyncio.run(b.poll_once(src))
    assert not b.is_bursting("porch") and b.next_poll_delay(src) == 30.0

    b.trigger_burst("porch")
    assert b.next_poll_delay(src) == 3.0
    mode[0] = "error"
    asyncio.run(b.poll_once(src))
    assert not b.is_bursting("porch") and b.next_poll_delay(src) == 30.0


def test_adaptive_poller_fast_confirmation_and_external_wakeup():
    m = Memory()
    m.add_camera("porch", "Porch cam", "porch")
    m.set_source("porch", "snapshot", url="http://192.168.1.50/shot.jpg", poll_s=2.0)
    pipe = Pipeline(m)
    calls = []
    frame_state = {"person": False, "polls": 0}

    def handler(req):
        frame_state["polls"] += 1
        return httpx.Response(200, content=jpeg(person=frame_state["person"]), headers={"content-type": "image/jpeg"})

    b = Bridge(pipe, analyze=fake_analyzer(pipe, calls), burst_poll_s=0.05, burst_window_s=0.35,
               client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))

    async def go():
        b.start()
        try:
            # Let initial empty frame poll & process, then wait out the initial burst window.
            await asyncio.sleep(0.45)
            calls_before = len(calls)
            polls_before = frame_state["polls"]

            # Motion starts (person arrives) and external wakeup wakes the 2.0s sleeping poller immediately.
            frame_state["person"] = True
            b.trigger_burst("porch")
            await asyncio.sleep(0.25)

            # Burst polls confirm the arrival rapidly (~0.25s, well under 2.0s) with only 1 new VLM call.
            assert frame_state["polls"] >= polls_before + 2
            assert len(calls) == calls_before + 1
            assert any(e["kind"] == "arrived" for e in m.events())
        finally:
            await b.stop()

    asyncio.run(go())
