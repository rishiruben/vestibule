#!/usr/bin/env python3
"""End to end: fake snapshot cameras -> real bridge -> real local VLM (Lemonade) -> memory.

Two fake cameras on 127.0.0.1 serve public eval photos on a script (no home footage):
- living: empty living room -> a person reading -> empty again
- petcam: a cat on the couch -> a dog on the sofa
The bridge polls both every 2 s while one local model call takes several seconds, so this
exercises the change gate, latest-frame-wins and round-robin under real latency.

  .venv/bin/python scripts/e2e_bridge.py [--model LFM3-VL-2B-GGUF] [--seconds 90]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from vestibule.ask import home_tz, local_time  # noqa: E402
from vestibule.bridge import Bridge  # noqa: E402
from vestibule.ingest import Pipeline  # noqa: E402
from vestibule.memory import Memory  # noqa: E402
from vestibule.vlm import VLMConfig  # noqa: E402

IMG = ROOT / "eval" / "images"
SCRIPT = {  # (seconds from start, image) — the camera shows that image from then on
    "living": [(0, "living_room_lr1.jpg"), (25, "sofa_reading.jpg"), (55, "living_room_lr1.jpg")],
    "petcam": [(0, "cat_couch.png"), (40, "puppy_sofa.jpg")],
}


def serve(t0: float) -> tuple[ThreadingHTTPServer, int]:
    cache = {p.name: p.read_bytes() for p in IMG.iterdir() if p.suffix in (".jpg", ".png")}

    class H(BaseHTTPRequestHandler):
        def do_GET(self):  # /living/shot.jpg
            cam = self.path.strip("/").split("/")[0]
            if cam not in SCRIPT:
                self.send_error(404); return
            now = time.monotonic() - t0
            name = [img for at, img in SCRIPT[cam] if at <= now][-1]
            body = cache[name]
            self.send_response(200)
            self.send_header("Content-Type", "image/png" if name.endswith(".png") else "image/jpeg")
            self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1]


async def run(model: str, seconds: float) -> dict:
    mem = Memory()
    t0 = time.monotonic()
    srv, port = serve(t0)
    mem.add_camera("living", "Living room cam", "living room")
    mem.add_camera("petcam", "Pet cam", "living room")
    for cid in SCRIPT:
        mem.set_source(cid, "snapshot", url=f"http://127.0.0.1:{port}/{cid}/shot.jpg", poll_s=2)
    bridge = Bridge(Pipeline(mem, VLMConfig(model=model)), heartbeat_s=600)
    bridge.start()
    try:
        while time.monotonic() - t0 < seconds:
            await asyncio.sleep(5)
            st = bridge.status()
            print("  ".join(f"{c['camera']}: polled={c['polled']} sent={c['sent']} same={c['unchanged']} "
                            f"dropped={c['dropped']} err={c['errors']}" for c in st["cameras"]), flush=True)
    finally:
        await bridge.stop()
        srv.shutdown()
    tz = home_tz()
    events = [{"t": round((e_ts := __import__('vestibule.memory', fromlist=['parse_iso']).parse_iso(e["ts"]).timestamp())
                          - (time.time() - (time.monotonic() - t0)), 0),
               "camera": e["camera_id"], "event": e["text"]} for e in mem.events()]
    return {"model": model, "seconds": seconds, "status": bridge.status(), "events": events}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="LFM3-VL-2B-GGUF")
    ap.add_argument("--seconds", type=float, default=90)
    a = ap.parse_args()
    res = asyncio.run(run(a.model, a.seconds))
    print("\nEvents (seconds after start):")
    for e in res["events"]:
        print(f"  {e['t']:>5.0f}s  {e['camera']:7} {e['event']}")
    out = ROOT / "eval" / "results" / "bridge_e2e.json"
    out.write_text(json.dumps(res, indent=2, default=str))
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
