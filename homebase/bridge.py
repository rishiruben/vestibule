"""Camera bridge: gets frames into Homebase without a browser tab open, on modest hardware.

Frames arrive two ways and take the same path:
- polled: snapshot cameras (any URL that returns a JPEG: Reolink, IP Webcam, go2rtc, Frigate...)
- pushed: a phone or browser page POSTs frames to the ingest app (`web.py`)

Then, per camera:
1. **Change gate.** A 64x48 grayscale thumbnail is compared with the last frame the model saw. If
   nothing moved, the camera's last scene is fed to the tracker again with no model call. That's
   what lets "everyone left" or "keys gone" confirm in a static room.
2. **Latest frame wins.** A small local model takes seconds per frame, so no backlog is ever
   queued. Each camera keeps one slot; a newer frame replaces an unprocessed one (counted as
   dropped). One worker sends one frame at a time to the local VLM, round-robin across cameras.
3. Scene -> change tracker -> memory (`ingest.Pipeline`).

Frames live only in memory, for as long as it takes to describe them: they're never written to
disk. Snapshot URLs must be loopback/LAN (the same rule as the model), credentials come from
environment variables, and they're redacted from every error and status message.
"""
from __future__ import annotations

import asyncio
import io
import os
import re
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Awaitable, Callable, Deque, Dict, List, Optional
from urllib.parse import urlencode

import httpx
from PIL import Image

from .ingest import FrameOutcome, Pipeline
from .memory import CameraSource
from .privacy import PrivacyError, is_local_url
from .scene import Scene
from . import secrets as secrets_store

THUMB = (64, 48)


def thumbnail(jpeg: bytes) -> bytes:
    with Image.open(io.BytesIO(jpeg)) as im:
        return im.convert("L").resize(THUMB, Image.BILINEAR).tobytes()


def frame_diff(a: Optional[bytes], b: bytes) -> float:
    """Mean absolute pixel difference (0-255) between two thumbnails; 255 if there's no previous frame."""
    if a is None or len(a) != len(b):
        return 255.0
    return sum(abs(x - y) for x, y in zip(a, b)) / len(b)


def redact(text: str, secrets_: List[str]) -> str:
    for s in secrets_:
        if s:
            text = text.replace(s, "***")
    return re.sub(r"(password|pwd|token)=[^&\s'\"]+", r"\1=***", text, flags=re.I)


@dataclass
class CamStats:
    polled: int = 0          # frames fetched or received
    unchanged: int = 0       # gated out: no model call, last scene reused
    sent: int = 0            # described by the model
    dropped: int = 0         # replaced by a newer frame before the model got to them
    errors: int = 0
    blocked: int = 0         # stopped by a never-record house rule (no model call, nothing stored)
    events: int = 0
    last_error: str = ""
    last_frame: Optional[str] = None
    last_summary: str = ""
    latencies: Deque[float] = field(default_factory=lambda: deque(maxlen=200))

    def as_dict(self) -> Dict[str, object]:
        lat = sorted(self.latencies)
        pct = lambda p: round(lat[min(len(lat) - 1, int(p * len(lat)))], 1) if lat else None  # noqa: E731
        return {"polled": self.polled, "unchanged": self.unchanged, "sent": self.sent, "dropped": self.dropped,
                "errors": self.errors, "blocked": self.blocked, "events": self.events, "last_error": self.last_error,
                "last_frame": self.last_frame, "last_summary": self.last_summary,
                "vlm_p50_s": pct(0.5), "vlm_p95_s": pct(0.95)}


Analyzer = Callable[[str, bytes, datetime], Awaitable[FrameOutcome]]


class Bridge:
    def __init__(self, pipeline: Pipeline, *, analyze: Optional[Analyzer] = None,
                 gate_threshold: float = 6.0, heartbeat_s: float = 300.0,
                 client: Optional[httpx.AsyncClient] = None,
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.pipeline = pipeline
        self.memory = pipeline.memory
        self.analyze: Analyzer = analyze or pipeline.process_frame
        self.gate_threshold, self.heartbeat_s = gate_threshold, heartbeat_s
        self.client = client
        self.clock = clock
        self.stats: Dict[str, CamStats] = {}
        self.paused = False
        self._thumb: Dict[str, bytes] = {}            # thumbnail of the last frame the model saw
        self._sent_at: Dict[str, float] = {}
        self._scene: Dict[str, Scene] = {}            # last scene per camera (reused when unchanged)
        self._slot: Dict[str, tuple] = {}             # latest pending frame per camera
        self._wake = asyncio.Event()
        self._order: List[str] = []
        self._tasks: List[asyncio.Task] = []

    def stat(self, cid: str) -> CamStats:
        return self.stats.setdefault(cid, CamStats())

    # ---------------------------------------------------------------- frames in

    def submit(self, camera_id: str, jpeg: bytes, ts: Optional[datetime] = None) -> Dict[str, object]:
        """Gate one frame. Returns {"queued": bool, "unchanged": bool, "paused": bool}."""
        st = self.stat(camera_id)
        ts = ts or self.clock()
        st.polled += 1
        st.last_frame = ts.strftime("%Y-%m-%dT%H:%M:%SZ")
        src = self.memory.source(camera_id)
        if self.paused or (src is not None and not src.enabled):
            return {"queued": False, "unchanged": False, "paused": True}
        try:
            th = thumbnail(jpeg)
        except Exception as exc:  # noqa: BLE001
            st.errors += 1
            st.last_error = f"unreadable frame: {exc.__class__.__name__}"
            return {"queued": False, "unchanged": False, "paused": False, "error": st.last_error}
        stale = time.monotonic() - self._sent_at.get(camera_id, 0) > self.heartbeat_s
        if camera_id in self._scene and frame_diff(self._thumb.get(camera_id), th) < self.gate_threshold and not stale:
            self.same(camera_id, ts)
            return {"queued": False, "unchanged": True, "paused": False}
        if camera_id in self._slot:
            st.dropped += 1
        self._slot[camera_id] = (jpeg, th, ts)
        if camera_id not in self._order:
            self._order.append(camera_id)
        self._wake.set()
        return {"queued": True, "unchanged": False, "paused": False}

    def same(self, camera_id: str, ts: Optional[datetime] = None) -> bool:
        """The view hasn't changed: feed the last scene again (no model call)."""
        scene = self._scene.get(camera_id)
        if scene is None or self.paused:
            return False
        st = self.stat(camera_id)
        out = self.pipeline.process_scene(camera_id, scene, ts or self.clock())
        if out.blocked_by:
            st.blocked += 1
            return False
        st.unchanged += 1
        st.events += len(out.changes)
        return True

    # ---------------------------------------------------------------- the model worker

    async def process_next(self) -> Optional[FrameOutcome]:
        """Describe one pending frame (round-robin across cameras). None if nothing is pending."""
        for _ in range(len(self._order)):
            cid = self._order.pop(0)
            self._order.append(cid)
            if cid in self._slot:
                jpeg, th, ts = self._slot.pop(cid)
                st = self.stat(cid)
                t0 = time.monotonic()
                try:
                    out = await self.analyze(cid, jpeg, ts)
                except PrivacyError as exc:
                    st.errors += 1
                    st.last_error = str(exc)
                    self.paused = True  # a privacy misconfiguration stops everything until fixed
                    raise
                if out.blocked_by:
                    st.blocked += 1
                    return out
                st.latencies.append(time.monotonic() - t0)
                if out.ok and out.scene is not None:
                    st.sent += 1
                    st.events += len(out.changes)
                    st.last_summary = out.scene.summary[:200]
                    self._scene[cid] = out.scene
                    self._thumb[cid] = th
                    self._sent_at[cid] = time.monotonic()
                    st.last_error = ""
                else:
                    st.errors += 1
                    st.last_error = out.error[:200]
                return out
        return None

    async def _worker(self) -> None:
        while True:
            await self._wake.wait()
            self._wake.clear()
            while self._slot:
                try:
                    await self.process_next()
                except PrivacyError:
                    return

    # ---------------------------------------------------------------- polling

    def _snapshot_request(self, src: CameraSource) -> tuple[str, Optional[tuple], List[str]]:
        user, pwd = secrets_store.get(src.secret_env)
        if src.source == "reolink":
            # Reolink HTTP API snapshot. Use a view-only camera account.
            base = src.url.rstrip("/")
            q = urlencode({"cmd": "Snap", "channel": 0, "rs": f"hb{int(time.time())}", "user": user, "password": pwd})
            return f"{base}/cgi-bin/api.cgi?{q}", None, [user, pwd]
        return src.url, ((user, pwd) if user else None), [user, pwd]

    async def fetch_snapshot(self, src: CameraSource) -> bytes:
        """One JPEG from a snapshot/Reolink camera. Raises with a redacted, human message."""
        if not is_local_url(src.url):
            raise ValueError("refused: snapshot URL must be a loopback/LAN address")
        url, auth, secret_vals = self._snapshot_request(src)
        own = self.client is None
        # Cameras serve HTTPS with their own self-signed certificate. The URL is already confined to
        # loopback/LAN, so accept it: encryption on the LAN is still better than plain HTTP.
        http = self.client or httpx.AsyncClient(timeout=10, follow_redirects=False,
                                                verify=not url.startswith("https://"))
        try:
            r = await http.get(url, auth=auth)
            ctype = r.headers.get("content-type", "")
            if r.status_code == 401:
                raise ValueError("the camera refused the username or password (HTTP 401)")
            if r.status_code >= 400:  # no URL in the message: it would carry the credentials
                raise ValueError(f"the camera returned HTTP {r.status_code}")
            if not ctype.startswith("image/"):
                detail = ""
                try:  # Reolink answers JSON on errors, e.g. [{"error": {"detail": "login failed"}}]
                    body = r.json()
                    item = body[0] if isinstance(body, list) and body else body
                    detail = (item.get("error") or {}).get("detail", "") if isinstance(item, dict) else ""
                except Exception:  # noqa: BLE001
                    pass
                raise ValueError(f"the camera answered, but not with an image ({detail or ctype or 'unknown'})"
                                 + (": check the username and password" if "login" in detail.lower() else ""))
            return r.content
        except ValueError as exc:
            raise ValueError(redact(str(exc), secret_vals)[:200]) from None
        except Exception as exc:  # noqa: BLE001
            reason = {"ConnectTimeout": "no answer (timed out)", "ConnectError": "connection refused or no route",
                      "ReadTimeout": "it stopped answering (timed out)"}.get(exc.__class__.__name__, exc.__class__.__name__)
            raise ValueError(f"couldn't reach the camera: {reason}") from None
        finally:
            if own:
                await http.aclose()

    async def test_camera(self, src: CameraSource) -> Dict[str, object]:
        """Grab one frame to check the connection. Reports size and timing only; the image is
        discarded immediately and never shown or stored."""
        t0 = time.monotonic()
        try:
            data = await self.fetch_snapshot(src)
        except ValueError as exc:
            return {"ok": False, "error": str(exc), "seconds": round(time.monotonic() - t0, 2)}
        info: Dict[str, object] = {"ok": True, "bytes": len(data), "seconds": round(time.monotonic() - t0, 2)}
        try:
            with Image.open(io.BytesIO(data)) as im:
                info["resolution"] = f"{im.width}x{im.height}"
        except Exception:  # noqa: BLE001
            info.update(ok=False, error="the camera sent something that isn't a readable image")
        return info

    async def poll_once(self, src: CameraSource) -> Dict[str, object]:
        st = self.stat(src.camera_id)
        try:
            data = await self.fetch_snapshot(src)
        except ValueError as exc:
            st.errors += 1
            st.last_error = f"snapshot failed: {exc}"[:200]
            return {"error": st.last_error}
        return self.submit(src.camera_id, data)

    async def _poller(self, camera_id: str) -> None:
        while True:
            src = self.memory.source(camera_id)
            if src is None:
                return
            if src.enabled and not self.paused:
                await self.poll_once(src)
            await asyncio.sleep(src.poll_s)

    # ---------------------------------------------------------------- lifecycle

    def start(self) -> None:
        """Start the model worker and one poller per snapshot/Reolink camera (call inside a running loop)."""
        self._tasks.append(asyncio.create_task(self._worker()))
        for src in self.memory.sources():
            if src.source in ("snapshot", "reolink"):
                t = asyncio.create_task(self._poller(src.camera_id))
                t._hb_camera = src.camera_id  # type: ignore[attr-defined]
                self._tasks.append(t)

    def start_camera(self, camera_id: str) -> None:
        """Begin polling a snapshot/Reolink camera added while running (no-op if not running)."""
        if self._tasks and not any(getattr(t, "_hb_camera", None) == camera_id for t in self._tasks):
            t = asyncio.create_task(self._poller(camera_id))
            t._hb_camera = camera_id  # type: ignore[attr-defined]
            self._tasks.append(t)

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()

    def status(self) -> Dict[str, object]:
        cams = {c.id: c for c in self.memory.cameras()}
        out = []
        for src in self.memory.sources():
            c = cams[src.camera_id]
            out.append({"camera": c.id, "name": c.name, "room": c.room, "source": src.source,
                        "enabled": src.enabled, "poll_s": src.poll_s, **self.stat(c.id).as_dict()})
        return {"paused": self.paused, "pending": sorted(self._slot), "cameras": out}
