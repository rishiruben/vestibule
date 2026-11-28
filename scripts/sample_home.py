#!/usr/bin/env python3
"""Run the Vestibule app on a synthetic sample home (no cameras, no real footage).

Replays the scripted day from eval/ask_day.json, shifted so it ends right now, adds a moment with
a baby (so the children rule has something to hold back), connects two agents and makes a few
requests so the audit log has entries. Then it serves the app.

  .venv/bin/python scripts/sample_home.py [--port 8090] [--db /tmp/vestibule-sample.db] [--model LFM3-VL-2B-GGUF]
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
from vestibule.agent_api import AgentAPI  # noqa: E402
from vestibule.audio import AudioEvent, AudioIngest  # noqa: E402
from vestibule.boundaries import Boundaries  # noqa: E402
from vestibule.bridge import Bridge  # noqa: E402
from vestibule.ingest import Pipeline  # noqa: E402
from vestibule.llm import LLMConfig  # noqa: E402
from vestibule.memory import Memory  # noqa: E402
from vestibule.policy import Policy  # noqa: E402
from vestibule.scene import normalize  # noqa: E402
from vestibule.watchers import Watcher, Watchers  # noqa: E402
from vestibule.web import build_app  # noqa: E402
from vestibule.workouts import WorkoutStore  # noqa: E402
from vestibule.frames import FrameStore  # noqa: E402
from vestibule.household import Household  # noqa: E402

SAMPLE_KEY = b"ZGVtby1rZXktbm90LXNlY3JldC0wMTIzNDU2Nzg5YWI="  # sample home only: synthetic pictures


def picture(text: str, night: bool = False) -> bytes:
    """A drawn placeholder 'frame' (no camera involved), so saved-frame review can be tried."""
    import io
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (768, 432), (28, 30, 28) if night else (214, 206, 190))
    d = ImageDraw.Draw(im)
    fg = (150, 160, 150) if night else (90, 80, 70)
    d.rectangle([60, 250, 420, 360], outline=fg, width=4)          # a sofa
    d.rectangle([560, 80, 700, 360], outline=fg, width=4)          # a bookshelf
    d.ellipse([440, 320, 540, 380], outline=fg, width=4)           # a pet bed
    d.text((20, 18), "SYNTHETIC SAMPLE FRAME", fill=fg)
    d.text((20, 36), text, fill=fg)
    out = io.BytesIO()
    im.save(out, format="JPEG", quality=80)
    return out.getvalue()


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
    frames_dir = Path(str(db) + "-frames")
    import shutil
    shutil.rmtree(frames_dir, ignore_errors=True)
    frames = FrameStore(mem, frames_dir, key=SAMPLE_KEY)
    ws = Watchers(mem, boundaries=b)
    ws.save(Watcher("porch-deliveries", "Porch deliveries", "item_appeared",
                    params={"rooms": ["porch"], "subjects": ["package", "parcel"]}, cooldown_s=300))
    ws.save(Watcher("overnight-porch", "Overnight porch", "room_activity",
                    params={"rooms": ["porch"], "start": "00:00", "end": "05:00"}, cooldown_s=300))
    pipe = Pipeline(mem, boundaries=b, household=Household(mem), frames=frames, watchers=ws)
    rng = random.Random(7)

    # Prior-day history so routine baselines & overnight anomalies work immediately.
    now_local = now.astimezone(tz)
    for d in (2, 1):
        base_day = now_local.date() - timedelta(days=d)
        k_ts = datetime.combine(base_day, datetime.min.time(), tz).replace(hour=8)
        for i in range(3):
            pipe.process_scene("kitchen", normalize({"pets": [{"kind": "dog", "activity": "eating"}]}),
                               k_ts + timedelta(seconds=10 * i))
        for i in range(4):
            pipe.process_scene("kitchen", normalize({"people": 0}), k_ts + timedelta(minutes=10, seconds=10 * i))
        p_ts = datetime.combine(base_day, datetime.min.time(), tz).replace(hour=15)
        for i in range(3):
            pipe.process_scene("porch", normalize({"people": {"count": 1, "activities": ["walking"]}}),
                               p_ts + timedelta(seconds=10 * i))
        for i in range(4):
            pipe.process_scene("porch", normalize({"people": 0}), p_ts + timedelta(minutes=5, seconds=10 * i))

    night_ts = now_local.replace(hour=2, minute=15, second=0, microsecond=0)
    if night_ts >= now_local:
        night_ts -= timedelta(days=1)
    for i in range(3):
        pipe.process_scene("porch", normalize({"people": {"count": 1, "activities": ["standing"]}}),
                           night_ts + timedelta(seconds=10 * i),
                           image=picture(f"porch {night_ts:%H:%M:%S}", night=True) if i == 0 else None)
    for i in range(4):
        pipe.process_scene("porch", normalize({"people": 0}), night_ts + timedelta(minutes=5, seconds=10 * i))

    segments = list(day["segments"])
    segments.append({"at": "10:00", "camera": "living", "frames": 8,
                     "scene": {"people": 1, "activities": ["holding a baby"], "summary": "a parent holding a baby on the sofa"}})
    segments.append({"at": "10:20", "camera": "living", "frames": 8, "scene": {"people": 0}})
    segments.append({"at": "14:00", "camera": "nursery", "frames": 6, "scene": {"people": 1, "activities": ["sleeping"]}})
    # Cross-room keys move right before 17:50 living-room sighting (stitched in Items trail).
    segments.append({"at": "17:38", "camera": "kitchen", "frames": 6,
                     "scene": {"people": 0, "objects": [["keys", "kitchen counter"]]}})
    segments.append({"at": "17:42", "camera": "kitchen", "frames": 8, "scene": {"people": 0}})
    # The night-vision mix-up: the dog on its bed, logged as a cat (try Fix on the Home timeline)
    segments.append({"at": "06:10", "camera": "living", "frames": 4, "night": True,
                     "scene": {"people": 0, "pets": [["cat", "resting on the pet bed"]]}})
    segments.append({"at": "06:20", "camera": "living", "frames": 4, "night": True, "scene": {"people": 0}})
    segments.sort(key=lambda s: s["at"])
    for seg in segments:
        t0 = datetime.fromisoformat(f"{day['date']}T{seg['at']}").replace(tzinfo=tz) + shift
        for i in range(seg["frames"]):
            raw = noisy(seg["scene"], rng)
            if seg["scene"].get("summary"):
                raw["summary"] = seg["scene"]["summary"]
            ts = t0 + timedelta(seconds=10 * i)
            img = picture(f"{seg['camera']} {ts.astimezone(tz):%H:%M:%S}", seg.get("night", False)) if i == 0 else None
            pipe.process_scene(seg["camera"], normalize(raw), ts, image=img)
    # Keep the living room and porch "online" with a fresh heartbeat of their last scene.
    for cid, scene in (("living", {"people": 2, "activities": ["watching tv"], "pets": [["dog", "lying on the rug"]],
                                    "objects": [["keys", "bookshelf"]]}), ("porch", {"people": 0}), ("kitchen", {"people": 0})):
        for i in range(3):
            pipe.process_scene(cid, normalize(noisy(scene, random.Random(1))), now - timedelta(seconds=30 - 10 * i))

    # Zero-storage audio events (doorbell shared; baby_crying auto-tagged children & withheld).
    aud = AudioIngest(mem, boundaries=b, watchers=ws)
    aud.process_event(AudioEvent("doorbell", 0.94, "porch", now - timedelta(minutes=25), detail="front door"))
    aud.process_event(AudioEvent("baby_crying", 0.89, "living", now - timedelta(minutes=45)))

    # Sample Rep Coach set + one pre-checked frame for Model Ladder stats.
    workouts = WorkoutStore(mem, frames, boundaries=b)
    reps = [{"n": n, "t": n * 2100, "bottom_t": n * 2100 - 900, "depth": 65 if n == 7 else 95,
             "rom": 55 if n == 7 else 85,
             "flags": [{"id": "shallow", "say": "Not deep enough: lower your hips", "joints": [23, 25, 27], "value": 65}] if n == 7 else []}
            for n in range(1, 9)]
    set_id = workouts.save({"summary": {
        "exercise": "squat", "count": 8, "form": 88, "seconds": 16.8, "pose_coverage": 0.98,
        "issues": [{"id": "shallow", "say": "Not deep enough: lower your hips", "reps": [7]}],
        "reps": reps, "version": "sample-1",
    }}, camera_id="living", now=now - timedelta(hours=2))
    mem.db.execute(
        "UPDATE workout_sets SET status='done', seen_as='squat', seen_model='LFM3-VL-2B-GGUF', "
        "coach=?, coach_model='LFM3-VL-2B-GGUF' WHERE id=?",
        ("Seven of your eight squats hit full depth at 2.1 seconds each. Rep 7 stayed shallow, so sit slightly deeper into your hips.", set_id),
    )
    pkg_ev = mem.db.execute(
        "SELECT e.observation_id, e.camera_id, e.subject FROM events e JOIN frames f ON f.observation_id=e.observation_id "
        "WHERE e.kind='object_appeared' AND e.subject='package' LIMIT 1"
    ).fetchone()
    if pkg_ev:
        frames.label(pkg_ev["observation_id"], pkg_ev["camera_id"], "object", pkg_ev["subject"], pkg_ev["subject"], now=now)
    mem.db.commit()

    pol = Policy(mem)
    hermes, _ = pol.add_grant("Hermes", cameras=["living", "porch", "kitchen"],
                              kinds=["presence", "activities", "pets", "objects", "workouts", "audio"],
                              detail="full", history_hours=24)
    cloud, _ = pol.add_grant("Cloud assistant", kinds=["presence"], detail="aggregate")
    api = AgentAPI(mem, pol, boundaries=b)
    api.who_is_home(hermes); api.where_is(hermes, "keys"); api.recent_events(hermes, hours=12)
    api.routine_status(hermes); api.recent_alerts(hermes)
    api.who_is_home(cloud); api.where_is(cloud, "keys")
    asyncio.run(api.daily_recap(cloud))
    return mem


def start_heartbeat(db: str, cameras, every_s: float = 30.0) -> None:
    """Keep the sample home's cameras 'online' (a real camera checks in at least every 30 s), without new events."""
    import sqlite3
    import threading
    import time

    def beat():
        con = sqlite3.connect(db)
        con.execute("PRAGMA busy_timeout=5000")
        marks = ",".join("?" * len(cameras))
        while True:
            ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            con.execute(f"UPDATE state SET updated=? WHERE camera_id IN ({marks})", (ts, *cameras))
            con.commit()
            time.sleep(every_s)

    threading.Thread(target=beat, daemon=True, name="sample-heartbeat").start()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8090)
    ap.add_argument("--db", default=str(Path(os.environ.get("TMPDIR", "/tmp")) / "vestibule-sample.db"))
    ap.add_argument("--model", default="LFM3-VL-2B-GGUF")
    a = ap.parse_args()
    mem = build(Path(a.db))
    import uvicorn
    b = Boundaries(mem)
    pipe = Pipeline(mem, boundaries=b, household=Household(mem),
                    frames=FrameStore(mem, Path(a.db + "-frames"), key=SAMPLE_KEY),
                    watchers=Watchers(mem, boundaries=b))
    app = build_app(Bridge(pipe), start_bridge=False, boundaries=b,
                    llm=LLMConfig(model=a.model))
    start_heartbeat(a.db, ("living", "porch", "kitchen"))
    print(f"Sample home at http://localhost:{a.port}/  (database {a.db})", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=a.port, log_level="warning")
    return 0


if __name__ == "__main__":
    sys.exit(main())
