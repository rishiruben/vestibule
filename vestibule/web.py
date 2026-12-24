"""Ingest app: where phones push frames, and where the resident checks the bridge.

- GET  /cam                         phone/browser capture page (pair it with the link from
                                    `python -m vestibule camera pair <id>`)
- POST /api/cameras/{id}/frame      one JPEG from that camera (header X-Camera-Token)
- POST /api/cameras/{id}/same       "view unchanged" ping from the page (no image)
- GET  /api/status                  bridge counters per camera            (this machine only)
- POST /api/pause | /api/resume     stop/start all indexing with one call (this machine only)
- GET  /workout                     workout page: pose tracking and rep counting in the browser
- POST /api/workouts                one finished set (this machine, or a paired camera's token)
- GET  /api/workouts[/{id}[/frames/{rep}]], DELETE /api/workouts/{id}     (this machine only)

A camera token can push frames for its own camera and nothing else. It can't read memory,
other cameras or the status page.
"""
from __future__ import annotations

import contextlib
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from .bridge import Bridge

STATIC = Path(__file__).parent / "static"


class SameOriginOnly:
    """Refuse anything that changes data when another website sent it.

    A page open in the resident's browser can post to http://localhost just as they can, and every
    household route trusts this machine. Browsers say where a request came from; scripts and cameras
    (which send neither header) carry their own token and aren't affected."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"] not in ("GET", "HEAD", "OPTIONS"):
            h = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
            site, origin = h.get("sec-fetch-site", ""), h.get("origin", "")
            foreign = site in ("cross-site", "same-site") or (
                bool(origin) and urlsplit(origin).netloc.lower() != h.get("host", "").lower())
            if foreign:
                r = JSONResponse({"error": "refused: this request came from another website"}, status_code=403)
                return await r(scope, receive, send)
        await self.app(scope, receive, send)


class Fresh(StaticFiles):
    """The browser checks with us before reusing a file, so an update never mixes old and new pages."""

    def file_response(self, *args, **kwargs):
        r = super().file_response(*args, **kwargs)
        r.headers["Cache-Control"] = "no-cache"
        r.headers["X-Content-Type-Options"] = "nosniff"
        return r


MAX_FRAME = 5_000_000
MAX_SET = 6_000_000
# The app shows words that came from agents, documents and cameras. It only ever runs its own scripts.
CSP = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' blob: data:; font-src 'self'; "
       "connect-src 'self'; manifest-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


def build_app(bridge: Bridge, *, start_bridge: bool = True, policy=None, boundaries=None, llm=None,
              clock=None) -> Starlette:
    from datetime import datetime, timezone
    from .app_api import app_routes
    from .boundaries import Boundaries
    from .house import House
    from .models import follow
    from .policy import Policy
    from .resident import resident_routes
    memory = bridge.memory
    boundaries = boundaries or getattr(bridge.pipeline, "boundaries", None) or Boundaries(memory)
    clock = clock or (lambda: datetime.now(timezone.utc))
    policy = policy or Policy(memory, clock)

    def _camera_auth(request: Request) -> Optional[str]:
        cid = request.path_params["camera_id"]
        token = request.headers.get("x-camera-token", "")
        return cid if memory.check_ingest_token(cid, token) else None

    house = House(bridge, policy=policy, boundaries=boundaries, llm=llm, clock=clock)

    def _local(request: Request) -> bool:
        """This computer, or a device the resident signed in."""
        return house.is_resident(request)

    async def frame(request: Request):
        cid = _camera_auth(request)
        if cid is None:
            return JSONResponse({"error": "unknown camera or bad camera token"}, status_code=401)
        body = await request.body()
        if not body or len(body) > MAX_FRAME:
            return JSONResponse({"error": "send one JPEG up to 5 MB"}, status_code=413 if body else 400)
        r = bridge.submit(cid, body)
        st = bridge.stat(cid)
        return JSONResponse({**r, "sent": st.sent, "unchanged_total": st.unchanged,
                             "last_summary": st.last_summary, "problem": st.problem})

    async def hello(request: Request):
        """Which camera this phone is, for its own page. Its token opens nothing else."""
        cid = _camera_auth(request)
        cam = memory.camera(cid) if cid else None
        if cam is None:
            return JSONResponse({"error": "unknown camera or bad camera token"}, status_code=401)
        return JSONResponse({"name": cam.name, "room": cam.room})

    async def same(request: Request):
        cid = _camera_auth(request)
        if cid is None:
            return JSONResponse({"error": "unknown camera or bad camera token"}, status_code=401)
        return JSONResponse({"reused": bridge.same(cid)})

    def _auth_or_local_cam(request: Request):
        cid = request.path_params["camera_id"]
        if _local(request):
            if memory.camera(cid) is None:
                return None, JSONResponse({"error": f"unknown camera {cid}"}, status_code=404)
            return cid, None
        authed = _camera_auth(request)
        if authed is None:
            return None, JSONResponse({"error": "unknown camera or bad camera token"}, status_code=401)
        return authed, None

    async def wake(request: Request):
        cid, err = _auth_or_local_cam(request)
        if err is not None:
            return err
        bridge.trigger_burst(cid)
        return JSONResponse({"ok": True, "camera": cid, "bursting": bridge.is_bursting(cid)})

    async def audio(request: Request):
        from .audio import AudioEvent, AudioIngest
        cid, err = _auth_or_local_cam(request)
        if err is not None:
            return err
        ing = AudioIngest(memory, boundaries=boundaries, watchers=getattr(pipe, "watchers", None))
        ctype = request.headers.get("content-type", "").lower()
        if ctype.startswith("application/json"):
            try:
                body = await request.json()
            except Exception:  # noqa: BLE001
                return JSONResponse({"error": "invalid JSON audio event"}, status_code=400)
            if not isinstance(body, dict):
                return JSONResponse({"error": "expected JSON object"}, status_code=400)
            ev = AudioEvent(
                kind=str(body.get("kind") or "other"),
                confidence=float(body.get("confidence", 1.0)),
                camera_id=cid,
                ts=clock(),
                detail=str(body.get("detail") or ""),
            )
            return JSONResponse(ing.process_event(ev))
        raw = await request.body()
        if not raw or len(raw) > MAX_FRAME:
            return JSONResponse({"error": "send PCM-16 audio up to 5 MB"}, status_code=413 if raw else 400)
        try:
            sr = int(request.query_params.get("sample_rate", 16000))
        except ValueError:
            return JSONResponse({"error": "sample_rate must be an integer"}, status_code=400)
        return JSONResponse(ing.process_pcm(cid, raw, sample_rate=sr, ts=clock()))

    async def status(request: Request):
        if not _local(request):
            return JSONResponse({"error": "sign in on this device first"}, status_code=403)
        return JSONResponse(bridge.status())

    async def pause(request: Request):
        if not _local(request):
            return JSONResponse({"error": "sign in on this device first"}, status_code=403)
        bridge.paused = request.url.path.endswith("/pause")
        return JSONResponse({"paused": bridge.paused})

    def _page(name: str, status: int = 200, csp: str = CSP) -> FileResponse:
        return FileResponse(STATIC / name, status_code=status, headers={
            "Cache-Control": "no-store", "Content-Security-Policy": csp, "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff"})

    async def app_page(request: Request):
        return _page("app.html") if _local(request) else _page("signin.html", 403)

    async def signin_page(request: Request):
        return _page("signin.html")

    async def cam_page(request: Request):
        return _page("cam.html")

    async def health(request: Request):
        return Response("ok")

    # ------------------------------------------------------------------ workouts
    from .frames import FrameStore
    from .workouts import WorkoutStore
    pipe = bridge.pipeline
    frames = getattr(pipe, "frames", None) or FrameStore(memory)
    workouts = WorkoutStore(memory, frames, boundaries=boundaries, questions=pipe.questions)
    pipe.workouts = workouts
    reviews: set = set()

    async def workout_page(request: Request):
        # The pose runtime is WebAssembly, served from here like everything else.
        return _page("workout.html", csp=CSP.replace("script-src 'self'", "script-src 'self' 'wasm-unsafe-eval'") + "; media-src 'self' blob:; worker-src 'self' blob:")

    async def save_workout(request: Request):
        import asyncio
        if _local(request):
            cid = request.headers.get("x-camera-id") or None
            if cid and not memory.camera(cid):
                cid = None
        else:
            cid = request.headers.get("x-camera-id", "")
            if not memory.check_ingest_token(cid, request.headers.get("x-camera-token", "")):
                return JSONResponse({"error": "pair this device as a camera first"}, status_code=401)
        body = await request.body()
        if not body or len(body) > MAX_SET:
            return JSONResponse({"error": "send one set up to 6 MB"}, status_code=413 if body else 400)
        try:
            import json as _json
            set_id = workouts.save(_json.loads(body), camera_id=cid, now=clock())
        except (ValueError, TypeError, KeyError) as exc:
            return JSONResponse({"error": str(exc) or "that set couldn't be read"}, status_code=400)
        task = asyncio.create_task(workouts.review(set_id, getattr(pipe, "vlm", None), llm))
        reviews.add(task)
        task.add_done_callback(reviews.discard)
        return JSONResponse({"id": set_id, "review": "/" if _local(request) else None})

    def _local_only(fn):
        async def wrapped(request: Request):
            if not _local(request):
                return JSONResponse({"error": "sign in on this device first"}, status_code=403)
            return await fn(request)
        return wrapped

    @_local_only
    async def list_workouts(request: Request):
        workouts.purge()
        sets, now = workouts.list(limit=int(request.query_params.get("limit", 30))), clock()
        return JSONResponse({"sets": sets, "days": {s["id"]: [house.day_name(s["started"], now), house.clock_time(s["started"])] for s in sets}})

    @_local_only
    async def get_workout(request: Request):
        s = workouts.get(int(request.path_params["set_id"]))
        return JSONResponse(s) if s else JSONResponse({"error": "no such set"}, status_code=404)

    @_local_only
    async def workout_frame(request: Request):
        img = workouts.frame(int(request.path_params["set_id"]), int(request.path_params["rep"]))
        if img is None:
            return JSONResponse({"error": "that frame was deleted or never saved"}, status_code=404)
        return Response(img, media_type="image/jpeg", headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

    @_local_only
    async def delete_workout(request: Request):
        return JSONResponse({"deleted": workouts.delete(int(request.path_params["set_id"]))})

    @contextlib.asynccontextmanager
    async def lifespan(app):
        import asyncio
        jobs = None
        if start_bridge:
            follow(memory, house.models.cfg, llm)
            await house.check_model()           # before the first picture: a model that isn't there must not be asked
            bridge.start()
            jobs = asyncio.create_task(house.jobs())
        yield
        if start_bridge:
            jobs.cancel()
            await asyncio.gather(jobs, return_exceptions=True)
            await bridge.stop()

    app = Starlette(routes=[
        Route("/", app_page), Route("/signin", signin_page), Route("/cam", cam_page), Route("/health", health),
        *app_routes(house), *resident_routes(house),
        Route("/api/cameras/{camera_id}/hello", hello), Route("/api/cameras/{camera_id}/frame", frame, methods=["POST"]),
        Route("/api/cameras/{camera_id}/same", same, methods=["POST"]),
        Route("/api/cameras/{camera_id}/wake", wake, methods=["POST"]),
        Route("/api/cameras/{camera_id}/audio", audio, methods=["POST"]),
        Route("/api/status", status), Route("/api/pause", pause, methods=["POST"]),
        Route("/api/resume", pause, methods=["POST"]),
        Route("/workout", workout_page),
        Route("/api/workouts", save_workout, methods=["POST"]),
        Route("/api/workouts", list_workouts, methods=["GET"]),
        Route("/api/workouts/{set_id:int}", get_workout, methods=["GET"]),
        Route("/api/workouts/{set_id:int}", delete_workout, methods=["DELETE"]),
        Route("/api/workouts/{set_id:int}/frames/{rep:int}", workout_frame),
        Mount("/static", Fresh(directory=STATIC)),
    ], middleware=[Middleware(SameOriginOnly)], lifespan=lifespan)
    app.state.house = house
    return app
