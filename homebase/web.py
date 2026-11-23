"""Ingest app: where phones push frames, and where the resident checks the bridge.

- GET  /cam                         phone/browser capture page (pair it with the link from
                                    `python -m homebase camera pair <id>`)
- POST /api/cameras/{id}/frame      one JPEG from that camera (header X-Camera-Token)
- POST /api/cameras/{id}/same       "view unchanged" ping from the page (no image)
- GET  /api/status                  bridge counters per camera            (this machine only)
- POST /api/pause | /api/resume     stop/start all indexing with one call (this machine only)

A camera token can push frames for its own camera and nothing else. It can't read memory,
other cameras or the status page.
"""
from __future__ import annotations

import contextlib
from pathlib import Path
from typing import Optional

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Route

from .bridge import Bridge

STATIC = Path(__file__).parent / "static"
MAX_FRAME = 5_000_000
LOCAL_CLIENTS = {"127.0.0.1", "::1", "localhost", "testclient"}


def build_app(bridge: Bridge, *, start_bridge: bool = True) -> Starlette:
    memory = bridge.memory

    def _camera_auth(request: Request) -> Optional[str]:
        cid = request.path_params["camera_id"]
        token = request.headers.get("x-camera-token", "")
        return cid if memory.check_ingest_token(cid, token) else None

    def _local(request: Request) -> bool:
        return (request.client.host if request.client else "") in LOCAL_CLIENTS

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
                             "last_summary": st.last_summary, "last_error": st.last_error})

    async def same(request: Request):
        cid = _camera_auth(request)
        if cid is None:
            return JSONResponse({"error": "unknown camera or bad camera token"}, status_code=401)
        return JSONResponse({"reused": bridge.same(cid)})

    async def status(request: Request):
        if not _local(request):
            return JSONResponse({"error": "status is only available on this machine"}, status_code=403)
        return JSONResponse(bridge.status())

    async def pause(request: Request):
        if not _local(request):
            return JSONResponse({"error": "only from this machine"}, status_code=403)
        bridge.paused = request.url.path.endswith("/pause")
        return JSONResponse({"paused": bridge.paused})

    async def cam_page(request: Request):
        return FileResponse(STATIC / "cam.html", headers={"Cache-Control": "no-store"})

    async def health(request: Request):
        return Response("ok")

    @contextlib.asynccontextmanager
    async def lifespan(app):
        if start_bridge:
            bridge.start()
        yield
        if start_bridge:
            await bridge.stop()

    return Starlette(routes=[
        Route("/cam", cam_page), Route("/health", health),
        Route("/api/cameras/{camera_id}/frame", frame, methods=["POST"]),
        Route("/api/cameras/{camera_id}/same", same, methods=["POST"]),
        Route("/api/status", status), Route("/api/pause", pause, methods=["POST"]),
        Route("/api/resume", pause, methods=["POST"]),
    ], lifespan=lifespan)
