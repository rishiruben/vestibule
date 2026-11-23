#!/usr/bin/env python3
"""Run the Homebase app on a synthetic demo home (no cameras, no real footage).

Replays the scripted day from eval/ask_day.json, shifted so it ends right now, adds a moment with
a baby (so the children rule has something to hold back), connects two agents and makes a few
requests so the audit log has entries. Then it serves the app.

  .venv/bin/python scripts/demo_app.py [--port 8090] [--db /tmp/homebase-demo.db] [--model LFM3-VL-2B-GGUF]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from eval_ask import noisy  # noqa: E402
from homebase.agent_api import AgentAPI  # noqa: E402
from homebase.boundaries import Boundaries  # noqa: E402
from homebase.bridge import Bridge  # noqa: E402
from homebase.ingest import Pipeline  # noqa: E402
from homebase.llm import LLMConfig  # noqa: E402
from homebase.memory import Memory  # noqa: E402
from homebase.policy import Policy  # noqa: E402
from homebase.scene import normalize  # noqa: E402
from homebase.web import build_app  # noqa: E402


def build(db: Path) -> Memory:
    if db.exists():
        db.unlink()
    for ext in ("-wal", "-shm"):
        Path(str(db) + ext).unlink(missing_ok=True)
    day = json.loads((ROOT / "eval" / "ask_day.json").read_text())
    tz = ZoneInfo(day["tz"])
    now = datetime.now(timezone.utc)
    script_end = datetime.fromisoformat(f"{day['date']}T{day['now']}").replace(tzinfo=tz)
    shift = now - script_end - timedelta(minutes=1)
    mem = Memory(db)
    for c in day["cameras"]:
        mem.add_camera(c["id"], c["name"], c["room"])
    mem.add_camera("nursery", "Nursery cam", "nursery")
    b = Boundaries(mem)
    pipe = Pipeline(mem, boundaries=b)
    rng = random.Random(7)
    segments = list(day["segments"])
    segments.append({"at": "10:00", "camera": "living", "frames": 8,
                     "scene": {"people": 1, "activities": ["holding a baby"], "summary": "a parent holding a baby on the sofa"}})
    segments.append({"at": "10:20", "camera": "living", "frames": 8, "scene": {"people": 0}})
    segments.append({"at": "14:00", "camera": "nursery", "frames": 6, "scene": {"people": 1, "activities": ["sleeping"]}})
    segments.sort(key=lambda s: s["at"])
    for seg in segments:
        t0 = datetime.fromisoformat(f"{day['date']}T{seg['at']}").replace(tzinfo=tz) + shift
        for i in range(seg["frames"]):
            raw = noisy(seg["scene"], rng)
            if seg["scene"].get("summary"):
                raw["summary"] = seg["scene"]["summary"]
            pipe.process_scene(seg["camera"], normalize(raw), t0 + timedelta(seconds=10 * i))
    # Keep the living room and porch "online" with a fresh heartbeat of their last scene.
    for cid, scene in (("living", {"people": 2, "activities": ["watching tv"], "pets": [["dog", "lying on the rug"]],
                                    "objects": [["keys", "bookshelf"]]}), ("porch", {"people": 0}), ("kitchen", {"people": 0})):
        for i in range(3):
            pipe.process_scene(cid, normalize(noisy(scene, random.Random(1))), now - timedelta(seconds=30 - 10 * i))
    pol = Policy(mem)
    hermes, _ = pol.add_grant("Hermes", cameras=["living", "porch", "kitchen"],
                              kinds=["presence", "activities", "pets", "objects"], detail="full", history_hours=24)
    cloud, _ = pol.add_grant("Cloud assistant", kinds=["presence"], detail="aggregate")
    api = AgentAPI(mem, pol, boundaries=b)
    api.who_is_home(hermes); api.where_is(hermes, "keys"); api.recent_events(hermes, hours=12)
    api.who_is_home(cloud); api.where_is(cloud, "keys")
    asyncio.run(api.daily_recap(cloud))
    return mem


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8090)
    ap.add_argument("--db", default=str(Path(os.environ.get("TMPDIR", "/tmp")) / "homebase-demo.db"))
    ap.add_argument("--model", default="LFM3-VL-2B-GGUF")
    a = ap.parse_args()
    mem = build(Path(a.db))
    import uvicorn
    b = Boundaries(mem)
    app = build_app(Bridge(Pipeline(mem, boundaries=b)), start_bridge=False, boundaries=b,
                    llm=LLMConfig(model=a.model))
    print(f"Demo home at http://localhost:{a.port}/  (database {a.db})", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=a.port, log_level="warning")
    return 0


if __name__ == "__main__":
    sys.exit(main())
