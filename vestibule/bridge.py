"""Camera bridge: gets frames into Vestibule without a browser tab open, on modest hardware.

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
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Deque, Dict, List, Optional, Tuple
from urllib.parse import urlencode

import httpx
from PIL import Image

from .closeup import GATE_AREA, changed_area, small
from .ingest import FrameOutcome, Pipeline
from .memory import CameraSource, parse_iso, utc_iso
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
    bursts: int = 0          # adaptive polling burst episodes triggered by motion
    last_error: str = ""
    problem: str = ""        # the same in plain words, for the resident
    last_frame: Optional[str] = None
    last_summary: str = ""
    latencies: Deque[float] = field(default_factory=lambda: deque(maxlen=200))

    def as_dict(self) -> Dict[str, object]:
        lat = sorted(self.latencies)
        pct = lambda p: round(lat[min(len(lat) - 1, int(p * len(lat)))], 1) if lat else None  # noqa: E731
        return {"polled": self.polled, "unchanged": self.unchanged, "sent": self.sent, "dropped": self.dropped,
                "errors": self.errors, "blocked": self.blocked, "events": self.events, "bursts": self.bursts,
                "last_error": self.last_error, "problem": self.problem, "last_frame": self.last_frame, "last_summary": self.last_summary,
                "vlm_p50_s": pct(0.5), "vlm_p95_s": pct(0.95)}


Analyzer = Callable[[str, bytes, datetime], Awaitable[FrameOutcome]]


async def _nothing() -> None:
    return None


def plainly(error: str) -> str:
    """Why a picture wasn't described, for whoever lives here. /api/status has the exact error."""
    for start, words in (("no model", "no model is chosen yet"), ("model not downloaded", "your model isn’t downloaded yet"), ("unreadable", "the picture can’t be read"), ("model call failed", "your model didn’t answer")):
        if error.startswith(start):
            return words
    return "your model’s answer made no sense"


class PrivacyModeOn(Exception):
    """The camera's own privacy switch is on: it won't give a picture, and Vestibule won't ask."""


class Bridge:
    def __init__(self, pipeline: Pipeline, *, analyze: Optional[Analyzer] = None,
                 gate_threshold: float = 6.0, gate_area: float = GATE_AREA, heartbeat_s: float = 300.0,
                 burst_poll_s: float = 3.0, burst_window_s: float = 18.0,
                 adaptive_polling: bool = True,
                 monotonic: Callable[[], float] = time.monotonic,
                 client: Optional[httpx.AsyncClient] = None,
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.pipeline = pipeline
        self.memory = pipeline.memory
        self.analyze: Analyzer = analyze or pipeline.process_frame
        self.between: Callable[[], Awaitable[Any]] = _nothing        # done between two pictures (models.lean)
        self.gate_threshold, self.heartbeat_s = gate_threshold, heartbeat_s
        self.gate_area = gate_area      # % of the picture that changed: catches a small figure in a wide view
        self.burst_poll_s = max(0.05, float(burst_poll_s))
        self.burst_window_s = max(0.0, float(burst_window_s))
        self.adaptive_polling = bool(adaptive_polling)
        self._monotonic = monotonic
        self.client = client
        self.clock = clock
        self.stats: Dict[str, CamStats] = {}
        self.stopped_by_error = ""      # a privacy misconfiguration stops everything until it's fixed
        self._thumb: Dict[str, bytes] = {}            # thumbnail of the last frame the model saw
        self._small: Dict[str, object] = {}           # its low-resolution picture, for the changed-area check
        self._sent_at: Dict[str, float] = {}
        self._burst_until: Dict[str, float] = {}       # camera_id -> monotonic deadline for fast burst polling
        self._poll_wake: Dict[str, asyncio.Event] = {} # per-camera wakeup event for immediate burst polling
        self._scene: Dict[str, Scene] = {}            # last scene per camera (reused when unchanged)
        self._slot: Dict[str, tuple] = {}             # latest pending frame per camera
        self._held: Dict[str, tuple] = {}             # a phone's last picture and its time, in memory only: for a look right now
        self._wake = asyncio.Event()
        self._order: List[str] = []
        self._tasks: List[asyncio.Task] = []
        self._reolink: Dict[str, object] = {}         # one logged-in session per Reolink camera
        self._turn: Dict[str, asyncio.Lock] = {}      # ... used by one at a time: a look can come in the middle of a check
        self._login_failed: Dict[str, tuple] = {}     # camera -> (monotonic time, credential fingerprint)
        self.login_backoff_s = 600.0                   # don't hammer a camera with a wrong password
        # Injectable for tests: async (host, user, password, camera_id) -> bytes | None (None = privacy mode)
        self.reolink_snapshot = self._reolink_baichuan_snapshot

    def stat(self, cid: str) -> CamStats:
        return self.stats.setdefault(cid, CamStats())

    # ---------------------------------------------------------------- stop watching

    @property
    def paused(self) -> bool:
        """Whether the resident stopped all watching. Saved, so a restart doesn't quietly start it again."""
        if self.stopped_by_error:
            return True
        p = self.memory.get_meta("paused")
        if not p:
            return False
        until = p.get("until") if isinstance(p, dict) else None
        if until and parse_iso(until) <= self.clock():
            self.memory.set_meta("paused", None)
            return False
        return True

    @paused.setter
    def paused(self, on: bool) -> None:
        self.pause() if on else self.resume()

    def pause(self, until: Optional[datetime] = None) -> None:
        self._held.clear()
        self.memory.set_meta("paused", {"since": utc_iso(self.clock()), "until": utc_iso(until) if until else None})

    def resume(self) -> None:
        self.stopped_by_error = ""
        self.memory.set_meta("paused", None)

    @property
    def paused_until(self) -> Optional[str]:
        p = self.memory.get_meta("paused") if self.paused else None
        return p.get("until") if isinstance(p, dict) else None

    def looking(self, camera_id: str) -> bool:
        """A picture is in, and the model is still on the first one: on a slow computer that takes a while."""
        st = self.stats.get(camera_id)
        return bool(st and st.last_frame and not (st.sent or st.blocked or st.problem or self.paused)
                    and self.clock() - parse_iso(st.last_frame) < timedelta(minutes=5))

    def is_bursting(self, camera_id: str) -> bool:
        return self.adaptive_polling and self._monotonic() < self._burst_until.get(camera_id, 0.0)

    def trigger_burst(self, camera_id: str, duration_s: Optional[float] = None) -> None:
        if not self.adaptive_polling:
            return
        dur = self.burst_window_s if duration_s is None else max(0.0, float(duration_s))
        if dur <= 0:
            return
        now = self._monotonic()
        prev = self._burst_until.get(camera_id, 0.0)
        if now >= prev:
            self.stat(camera_id).bursts += 1
        self._burst_until[camera_id] = max(prev, now + dur)
        if camera_id in self._poll_wake:
            self._poll_wake[camera_id].set()

    def next_poll_delay(self, src: CameraSource) -> float:
        if not self.adaptive_polling or not src.enabled or self.paused:
            return src.poll_s
        if self.is_bursting(src.camera_id):
            return min(self.burst_poll_s, src.poll_s)
        return src.poll_s

    # ---------------------------------------------------------------- frames in

    def submit(self, camera_id: str, jpeg: bytes, ts: Optional[datetime] = None) -> Dict[str, object]:
        """Gate one frame. Returns {"queued": bool, "unchanged": bool, "paused": bool, "bursting": bool}."""
        st = self.stat(camera_id)
        ts = ts or self.clock()
        st.polled += 1
        st.last_frame = ts.strftime("%Y-%m-%dT%H:%M:%SZ")
        src = self.memory.source(camera_id)
        if self.paused or (src is not None and not src.enabled):
            return {"queued": False, "unchanged": False, "paused": True}
        try:
            th = thumbnail(jpeg)
            sm = small(jpeg)
        except Exception as exc:  # noqa: BLE001
            st.errors += 1
            st.last_error = f"unreadable frame: {exc.__class__.__name__}"
            st.problem = plainly(st.last_error)
            return {"queued": False, "unchanged": False, "paused": False, "error": st.last_error}
        if src is None or src.source == "browser":
            self._held[camera_id] = (jpeg, ts)
        cl = getattr(self.pipeline, "closeups", None)
        if cl is not None:
            cl.see(camera_id, jpeg, ts, sm)   # cheap: where someone stayed, for close-ups later
        diff = frame_diff(self._thumb.get(camera_id), th)
        moved = changed_area(self._small.get(camera_id), sm) >= self.gate_area
        stale = self._monotonic() - self._sent_at.get(camera_id, 0.0) > self.heartbeat_s
        if camera_id in self._scene and diff < self.gate_threshold and not moved and not stale:
            self.same(camera_id, ts)
            tick = getattr(self.pipeline, "closeup_tick", None)
            if tick is not None and (getattr(self.pipeline, "closeups", None) is not None
                                     or getattr(self.pipeline, "plants", None) is not None):
                tick(camera_id, jpeg, self._scene[camera_id], ts)
            return {"queued": False, "unchanged": True, "paused": False, "bursting": self.is_bursting(camera_id)}
        if camera_id in self._slot:
            st.dropped += 1
        self._slot[camera_id] = (jpeg, th, ts, sm)
        if camera_id not in self._order:
            self._order.append(camera_id)
        if (camera_id not in self._scene) or (diff >= self.gate_threshold) or moved:
            self.trigger_burst(camera_id)
        self._wake.set()
        return {"queued": True, "unchanged": False, "paused": False, "bursting": self.is_bursting(camera_id)}

    def same(self, camera_id: str, ts: Optional[datetime] = None) -> bool:
        """The view hasn't changed: feed the last scene again (no model call)."""
        scene = self._scene.get(camera_id)
        if camera_id in self._held and not self.paused:
            self._held[camera_id] = (self._held[camera_id][0], ts or self.clock())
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
                jpeg, th, ts, sm = self._slot.pop(cid)
                st = self.stat(cid)
                t0 = time.monotonic()
                try:
                    out = await self.analyze(cid, jpeg, ts)
                except PrivacyError as exc:
                    st.errors += 1
                    st.last_error = st.problem = str(exc)
                    self.stopped_by_error = str(exc)  # a privacy misconfiguration stops everything until fixed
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
                    self._small[cid] = sm
                    self._sent_at[cid] = self._monotonic()
                    st.last_error = st.problem = ""
                else:
                    st.errors += 1
                    st.last_error, st.problem = out.error[:200], plainly(out.error)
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
                await self.between()

    async def deliver_alerts(self) -> int:
        """Send alerts waiting for a webhook, wherever they came from. Returns how many went out."""
        ws = getattr(self.pipeline, "watchers", None)
        return await ws.deliver_pending(client=self.client, now=self.clock()) if ws is not None else 0

    async def _deliverer(self, every_s: float = 2.0) -> None:
        while True:
            try:
                await self.deliver_alerts()
            except Exception:  # noqa: BLE001 - a bad webhook never stops the bridge
                pass
            await asyncio.sleep(every_s)

    # ---------------------------------------------------------------- polling

    def _snapshot_request(self, src: CameraSource) -> tuple[str, Optional[tuple], List[str]]:
        user, pwd = secrets_store.get(src.secret_env)
        return src.url, ((user, pwd) if user else None), [user, pwd]

    async def _reolink_baichuan_snapshot(self, host: str, user: str, pwd: str, camera_id: str) -> Optional[bytes]:
        """Snapshot over Reolink's own protocol (port 9000), via reolink-aio (MIT; the library Home
        Assistant uses). Works with the camera's web (HTTP/HTTPS) and RTSP access switched off."""
        try:
            from reolink_aio.api import Host
        except ImportError:  # pragma: no cover
            raise ValueError("Reolink support needs the reolink-aio package (pip install reolink-aio)") from None
        h = self._reolink.get(camera_id)
        if h is None:
            h = Host(host, user, pwd, bc_only=True, timeout=15)
            try:
                await h.get_host_data()
            except BaseException:
                try:
                    await h.logout()   # close the half-open connection
                except Exception:  # noqa: BLE001
                    pass
                raise
            self._reolink[camera_id] = h
        try:
            return await h.get_snapshot(0, "main")
        except Exception:
            self._reolink.pop(camera_id, None)   # stale session: log in again next time
            try:
                await h.logout()
            except Exception:  # noqa: BLE001
                pass
            raise

    async def fetch_snapshot(self, src: CameraSource) -> bytes:
        """One JPEG from a snapshot/Reolink camera. Raises with a redacted, human message."""
        if not is_local_url(src.url):
            raise ValueError("refused: snapshot URL must be a loopback/LAN address")
        if src.source == "reolink":
            user, pwd = secrets_store.get(src.secret_env)
            if not (user and pwd):
                raise ValueError(f"no username/password yet: run python -m vestibule camera secret {src.camera_id}")
            from urllib.parse import urlparse
            import hashlib
            host = urlparse(src.url).hostname or ""
            fp = hashlib.sha256(f"{user}\0{pwd}".encode()).hexdigest()
            failed = self._login_failed.get(src.camera_id)
            if failed and failed[1] == fp and time.monotonic() - failed[0] < self.login_backoff_s:
                wait = int(self.login_backoff_s - (time.monotonic() - failed[0]))
                raise ValueError(f"waiting {wait // 60 + 1} min before retrying after a failed login, so the camera "
                                 "doesn't lock the account (entering a new password retries right away)")
            fresh = src.camera_id not in self._reolink
            try:
                async with self._turn.setdefault(src.camera_id, asyncio.Lock()):
                    img = await asyncio.wait_for(self.reolink_snapshot(host, user, pwd, src.camera_id), timeout=25)
            except asyncio.TimeoutError:
                if fresh:  # Reolinks reject a wrong login by silently dropping the connection
                    self._login_failed[src.camera_id] = (time.monotonic(), fp)
                    raise ValueError("the camera didn't accept the login: usually a wrong username or password, "
                                     "or the account isn't allowed to view") from None
                raise ValueError("couldn't reach the camera: no answer on port 9000 (timed out)") from None
            except ValueError:
                raise
            except Exception as exc:  # noqa: BLE001
                msg = redact(f"{exc.__class__.__name__}: {exc}", [user, pwd])
                if "login" in msg.lower() or "credential" in msg.lower() or "password" in msg.lower():
                    self._login_failed[src.camera_id] = (time.monotonic(), fp)
                    raise ValueError("the camera refused the username or password") from None
                raise ValueError(f"the camera didn't give a snapshot ({msg[:120]})") from None
            self._login_failed.pop(src.camera_id, None)
            if img is None:
                raise PrivacyModeOn()
            return img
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

    async def view(self, camera_id: str) -> Tuple[bytes, datetime]:
        """What a camera shows right now, and when that was: a fresh picture, or a phone's last one. Nothing is stored."""
        src, name = self.memory.source(camera_id), self.memory.camera(camera_id).name
        if src is None or not src.enabled:
            raise ValueError(f"{name} is switched off.")
        if src.source == "browser":
            if camera_id not in self._held:
                raise ValueError(f"{name} hasn’t sent a picture yet.")
            return self._held[camera_id]
        try:
            return await self.fetch_snapshot(src), self.clock()
        except PrivacyModeOn:
            raise ValueError(f"{name} has its own privacy mode on, so it gives no picture.") from None
        except ValueError as exc:
            raise ValueError(f"{name} gave no picture: {exc}.") from None

    async def test_camera(self, src: CameraSource) -> Dict[str, object]:
        """Grab one frame to check the connection. Reports size and timing only; the image is
        discarded immediately and never shown or stored."""
        t0 = time.monotonic()
        try:
            data = await self.fetch_snapshot(src)
        except PrivacyModeOn:
            return {"ok": False, "error": "the camera is in privacy mode, so it won't give a picture (that's respected)",
                    "seconds": round(time.monotonic() - t0, 2)}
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
        except PrivacyModeOn:   # the camera's own privacy switch: honour it, not an error
            st.blocked += 1
            st.last_error = st.problem = ""
            self._burst_until.pop(src.camera_id, None)
            return {"queued": False, "paused": True, "privacy_mode": True}
        except ValueError as exc:
            st.errors += 1
            st.last_error, st.problem = f"snapshot failed: {exc}"[:200], str(exc)[:200]
            self._burst_until.pop(src.camera_id, None)
            return {"error": st.last_error}
        return self.submit(src.camera_id, data)

    async def _poller(self, camera_id: str) -> None:
        ev = self._poll_wake.setdefault(camera_id, asyncio.Event())
        while True:
            src = self.memory.source(camera_id)
            if src is None:
                self._poll_wake.pop(camera_id, None)
                return
            if src.enabled and not self.paused:
                await self.poll_once(src)
            delay = self.next_poll_delay(src)
            # Clear after poll_once so a burst triggered by this poll sleeps burst_poll_s instead of spinning,
            # while external trigger_burst() calls during sleep wake the poller immediately.
            ev.clear()
            try:
                await asyncio.wait_for(ev.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass

    # ---------------------------------------------------------------- lifecycle

    def start(self) -> None:
        """Start the model worker and one poller per snapshot/Reolink camera (call inside a running loop)."""
        self._tasks.append(asyncio.create_task(self._worker()))
        self._tasks.append(asyncio.create_task(self._deliverer()))
        for src in self.memory.sources():
            if src.source in ("snapshot", "reolink"):
                t = asyncio.create_task(self._poller(src.camera_id))
                t._vst_camera = src.camera_id  # type: ignore[attr-defined]
                self._tasks.append(t)

    def start_camera(self, camera_id: str) -> None:
        """Begin polling a snapshot/Reolink camera added while running (no-op if not running)."""
        if self._tasks and not any(getattr(t, "_vst_camera", None) == camera_id for t in self._tasks):
            t = asyncio.create_task(self._poller(camera_id))
            t._vst_camera = camera_id  # type: ignore[attr-defined]
            self._tasks.append(t)

    def forget_camera(self, camera_id: str) -> None:
        """A camera was removed: stop polling it and drop what's held about it. Its last picture too."""
        for t in [t for t in self._tasks if getattr(t, "_vst_camera", None) == camera_id]:
            t.cancel()
            self._tasks.remove(t)
        for d in (self.stats, self._thumb, self._small, self._sent_at, self._burst_until, self._poll_wake, self._scene,
                  self._slot, self._held, self._reolink, self._login_failed):
            d.pop(camera_id, None)
        if camera_id in self._order:
            self._order.remove(camera_id)
        for name in ("trackers", "sticky", "_image", "_last_ts", "_verified", "_cl_tasks"):
            getattr(self.pipeline, name, {}).pop(camera_id, None)

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        for h in list(self._reolink.values()):
            try:
                await h.logout()  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                pass
        self._reolink.clear()

    def status(self) -> Dict[str, object]:
        cams = {c.id: c for c in self.memory.cameras()}
        out = []
        for src in self.memory.sources():
            c = cams[src.camera_id]
            out.append({"camera": c.id, "name": c.name, "room": c.room, "source": src.source,
                        "enabled": src.enabled, "poll_s": src.poll_s,
                        "bursting": self.is_bursting(c.id),
                        "effective_poll_s": round(self.next_poll_delay(src), 1),
                        **self.stat(c.id).as_dict()})
        return {"paused": self.paused, "paused_until": self.paused_until, "stopped_by_error": self.stopped_by_error,
                "pending": sorted(self._slot), "cameras": out}
