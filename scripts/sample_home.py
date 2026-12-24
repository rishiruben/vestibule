#!/usr/bin/env python3
"""Run the Vestibule app on a made-up home (no cameras, no real footage).

It's always the evening here: the sample runs on its own clock, which starts at 8:41 pm today. Two
people, a baby and a dog live in six rooms with a week of history, three agents know the house, and
one of them is waiting at the door for your answer. A little keeps happening while you look around.

  .venv/bin/python scripts/sample_home.py [--port 8090] [--db /tmp/vestibule-sample.db] [--model LFM3-VL-2B-GGUF] [--still]
"""
from __future__ import annotations

import argparse
import asyncio
import io
import os
import random
import shutil
import sys
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from vestibule.agent_api import AgentAPI  # noqa: E402
from vestibule.audio import AudioEvent, AudioIngest  # noqa: E402
from vestibule.boundaries import Boundaries  # noqa: E402
from vestibule.bridge import Bridge  # noqa: E402
from vestibule.door import Door  # noqa: E402
from vestibule.frames import FrameStore  # noqa: E402
from vestibule.household import Household  # noqa: E402
from vestibule.ingest import Pipeline  # noqa: E402
from vestibule.llm import LLMConfig  # noqa: E402
from vestibule.memory import Memory, utc_iso  # noqa: E402
from vestibule.plants import PlantWatcher  # noqa: E402
from vestibule.policy import Policy  # noqa: E402
from vestibule.redact_image import ImageSharing  # noqa: E402
from vestibule.scene import normalize  # noqa: E402
from vestibule.sources import Sources  # noqa: E402
from vestibule.telling import understand  # noqa: E402
from vestibule.vlm import VLMConfig  # noqa: E402
from vestibule.watchers import Watcher, Watchers  # noqa: E402
from vestibule.web import build_app  # noqa: E402
from vestibule.workouts import WorkoutStore  # noqa: E402

SAMPLE_KEY = b"ZGVtby1rZXktbm90LXNlY3JldC0wMTIzNDU2Nzg5YWI="  # sample home only: made-up pictures
TZ = ZoneInfo("America/New_York")
EVENING = dtime(20, 41)
CAMERAS = [("living", "Living room cam", "living room"), ("kitchen", "Kitchen cam", "kitchen"), ("porch", "Porch cam", "porch"),
           ("office", "Office cam", "office"), ("bedroom", "Bedroom cam", "bedroom"), ("nursery", "Nursery cam", "nursery")]


def S(people: int = 0, *doing: str, pets: Tuple = (), things: Tuple = (), food: Tuple = ()) -> Dict[str, Any]:
    return {"people": {"count": people, "activities": list(doing)}, "pets": [{"kind": k, "activity": a} for k, a in pets],
            "objects": [{"name": n, "location": l} for n, l in things], "food": [{"name": f} for f in food]}


KEYS = lambda place: ("keys", place)  # noqa: E731
DOG = lambda doing: ("dog", doing)  # noqa: E731
Day = List[Tuple[str, str, Dict[str, Any]]]

# What each camera sees from that time on, until its next line.
WEEKDAY: Day = [
    ("06:38", "bedroom", S(2, "getting dressed")), ("07:04", "bedroom", S()),
    ("06:55", "nursery", S(1, "feeding a baby")), ("07:18", "nursery", S()),
    ("07:10", "kitchen", S(1, "making coffee", things=(KEYS("counter"),))),
    ("07:39", "living", S()),
    ("07:40", "kitchen", S(2, "eating breakfast", pets=(DOG("eating from its bowl"),), things=(KEYS("counter"),), food=("oatmeal", "coffee"))),
    ("08:06", "kitchen", S(1, "washing up", things=(KEYS("counter"),))), ("08:14", "kitchen", S()),
    ("08:15", "porch", S(1, "locking the door")), ("08:17", "porch", S()),
    ("08:24", "living", S(0, pets=(DOG("sleeping on the sofa"),))),
    ("09:06", "office", S(1, "working at a desk", things=(("laptop", "desk"),))),
    ("10:02", "living", S(1, "holding a baby", pets=(DOG("sleeping on the sofa"),))),
    ("10:41", "living", S(0, pets=(DOG("sleeping on the sofa"),))),
    ("12:26", "office", S(0, things=(("laptop", "desk"),))),
    ("12:31", "kitchen", S(1, "making lunch", food=("sandwich",))), ("12:58", "kitchen", S()),
    ("13:02", "office", S(1, "working at a desk", things=(("laptop", "desk"),))),
    ("13:12", "nursery", S(1, "putting a baby to bed")), ("13:21", "nursery", S()),
    ("14:34", "living", S(1, "playing with a baby", pets=(DOG("sitting on the rug"),))), ("15:12", "living", S(0, pets=(DOG("waiting by the door"),))),
    ("16:58", "office", S()),
    ("17:44", "porch", S(1, "coming home")), ("17:46", "porch", S()),
    ("17:48", "living", S(1, "greeting the dog", pets=(DOG("waiting by the door"),))),
    ("17:51", "kitchen", S(1, "putting away groceries", things=(KEYS("counter"),))), ("17:57", "kitchen", S()),
    ("17:58", "living", S(0, things=(KEYS("coffee table"),))),
    ("18:09", "kitchen", S(2, "cooking", "chopping vegetables", pets=(DOG("sitting by the stove"),), food=("pasta",))),
    ("18:52", "kitchen", S(2, "eating dinner", pets=(DOG("sitting by the table"),), food=("pasta",))), ("19:22", "kitchen", S()),
    ("19:26", "nursery", S(2, "reading to a baby")), ("19:52", "nursery", S()),
    ("19:57", "living", S(2, "watching tv", pets=(DOG("lying on the rug"),), things=(KEYS("bookshelf"),))),
]
WEEKEND: Day = [x for x in WEEKDAY if x[1] != "office" and x[2]["people"].get("activities") not in (["locking the door"], ["coming home"])] + [
    ("10:48", "porch", S(2, "going for a walk", pets=(DOG("walking"),))), ("10:50", "porch", S()),
    ("11:52", "porch", S(2, "coming home", pets=(DOG("walking"),))), ("11:54", "porch", S())]
# Both out all day, and the baby at daycare: only the dog is home.
OUT: Day = [x for x in WEEKDAY if not "09:00" <= x[0] <= "17:00"] + [("15:12", "living", S(0, pets=(DOG("waiting by the door"),)))]
NIGHT: Day = [("21:58", "living", S(0, pets=(DOG("lying on the rug"),))), ("22:20", "bedroom", S(2, "reading in bed")), ("22:52", "bedroom", S(2, "sleeping"))]
# Only today: somebody on the porch at night, and a delivery.
ONLY_TODAY: Day = [
    ("02:14", "porch", S(1, "standing at the door")), ("02:16", "porch", S()),
    ("11:32", "porch", S(1, "delivering a package", things=(("package", "doorstep"),))), ("11:34", "porch", S(0, things=(("package", "doorstep"),))),
    ("17:44", "porch", S(1, "coming home", things=(("package", "doorstep"),))), ("17:46", "porch", S()),
    ("17:51", "kitchen", S(1, "opening a package", things=(("package", "table"), KEYS("counter")))),
]


# ---------------------------------------------------------------- pictures

def picture(room: str, scene: Dict[str, Any], stamp: str, night: bool = False) -> bytes:
    """A drawn stand-in for a camera picture, so reviewing and blurring have something to show."""
    from PIL import Image, ImageDraw, ImageFont, ImageOps
    walls = {"living room": "#D9D4CB", "kitchen": "#D6DCDD", "porch": "#C4CDD2", "office": "#D8D7D3", "bedroom": "#D3D2DA", "nursery": "#DDD8D2"}
    W, H = 768, 432
    im = Image.new("RGB", (W, H), walls.get(room, "#D8D6D0"))
    d = ImageDraw.Draw(im)
    d.rectangle([0, 300, W, H], fill="#A79C8E")
    if room == "living room":
        d.rectangle([90, 215, 420, 330], fill="#5E6D78"); d.rectangle([70, 250, 110, 345], fill="#52606A"); d.rectangle([400, 250, 440, 345], fill="#52606A")
        d.rectangle([600, 90, 720, 330], fill="#7B6552"); [d.line([600, y, 720, y], fill="#5F4D3E", width=4) for y in (150, 210, 270)]
        d.ellipse([200, 350, 560, 425], fill="#8E8377")
    elif room == "kitchen":
        d.rectangle([0, 235, 520, 330], fill="#EDEBE6"); d.rectangle([0, 225, 520, 240], fill="#6B6F70"); d.rectangle([560, 80, 700, 340], fill="#B9C0C2")
        d.rectangle([90, 60, 330, 140], fill="#EDEBE6"); d.rectangle([330, 215, 430, 228], fill="#2E3233")
    elif room == "porch":
        d.rectangle([290, 70, 450, 320], fill="#7A4A3A"); d.ellipse([425, 195, 438, 208], fill="#D8C79A"); d.rectangle([250, 318, 490, 336], fill="#8D8D88")
    elif room == "office":
        d.rectangle([120, 240, 560, 258], fill="#7B6552"); d.rectangle([140, 258, 156, 380], fill="#7B6552"); d.rectangle([524, 258, 540, 380], fill="#7B6552")
        d.rectangle([260, 160, 400, 236], fill="#33393C"); d.rectangle([620, 60, 730, 200], fill="#BFD3DC")
    else:
        d.rectangle([120, 250, 560, 360], fill="#B8B3C2"); d.rectangle([120, 200, 150, 380], fill="#7B6552"); d.rectangle([530, 200, 560, 380], fill="#7B6552")
    for i in range(scene["people"]["count"]):
        x = 210 + 150 * i
        d.rounded_rectangle([x - 38, 205, x + 38, 350], 30, fill=("#3E5B6E", "#8A5A4A", "#55624A")[i % 3]); d.ellipse([x - 26, 150, x + 26, 206], fill="#C99C7C")
    if any("baby" in a for a in scene["people"]["activities"]):
        d.rounded_rectangle([232, 262, 296, 308], 20, fill="#E9E2D2"); d.ellipse([276, 250, 312, 286], fill="#D9AE90")
    if scene["pets"]:
        d.ellipse([470, 350, 610, 404], fill="#C79A5B"); d.ellipse([590, 332, 640, 380], fill="#C79A5B"); d.ellipse([622, 340, 636, 366], fill="#8F6A39")
    for i, o in enumerate(scene["objects"]):
        box = [640 - 90 * i, 300, 700 - 90 * i, 342] if o["name"] == "package" else [470 + 60 * i, 226, 492 + 60 * i, 238]
        d.rectangle(box, fill="#B88A57" if o["name"] == "package" else "#D9B64A" if o["name"] == "keys" else "#3A4144")
    if night:
        im = ImageOps.colorize(ImageOps.autocontrast(ImageOps.grayscale(im)), "#0C100F", "#B9C7BF")
        d = ImageDraw.Draw(im)
    d.text((16, 12), f"DRAWN SAMPLE, NOT A CAMERA   {stamp}", fill="#F2F2EE" if night else "#3B4043", font=ImageFont.load_default(17))
    out = io.BytesIO()
    im.save(out, format="JPEG", quality=84)
    return out.getvalue()


# ---------------------------------------------------------------- the week

DOCUMENTS = {
    "Daycare newsletter.txt": "Daycare newsletter, week 51\n\nWe are closed from December 24 to January 1. Please label mittens and hats.\n"
                              "Questions? Call Dana Whitfield at 555-0142 or write to dana@littlefoot.example.\n",
    "Plumber quote.txt": "Quote 2210, Harbor Plumbing\n\nReplace the kitchen tap and the shut-off valve: $385 including parts.\n"
                         "Visit planned for Tuesday between 9 and 11 am at 14 Alder Lane. Account 4471 2209 for the deposit.\n",
    "Dinner plan.txt": "Dinner plan\n\nMonday pasta, Tuesday lentil soup, Wednesday fish tacos, Thursday leftovers, Friday pizza.\nBuy: limes, tortillas, parmesan.\n",
}


def evening(real: Optional[datetime] = None) -> datetime:
    """8:41 pm today, at the sample home."""
    real = real or datetime.now(timezone.utc)
    return datetime.combine(real.astimezone(TZ).date(), EVENING, TZ).astimezone(timezone.utc)


def build(db: Path, now: Optional[datetime] = None) -> Memory:
    """Write the sample home's database: a week of days, today up to `now`, and what the agents asked."""
    now = now or evening()
    for f in (db, Path(str(db) + "-wal"), Path(str(db) + "-shm")):
        f.unlink(missing_ok=True)
    for d in ("-frames", "-documents"):
        shutil.rmtree(str(db) + d, ignore_errors=True)
    mem = Memory(db)
    mem.db.execute("PRAGMA synchronous=OFF")      # made-up data: quick to write beats safe on a power cut
    for cid, name, room in CAMERAS:
        mem.add_camera(cid, name, room)
    clock = {"t": now}
    tell: Callable[[], datetime] = lambda: clock["t"]
    b = Boundaries(mem, TZ)
    house = Household(mem)
    house.save_profile({"people": 2, "pets": [{"kind": "dog", "count": 1, "name": "Biscuit"}], "watch": ["keys", "package"],
                        "cameras": {"living": {"in_view": "sofa, bookshelf, coffee table, rug, TV"}, "kitchen": {"in_view": "counter, stove, fridge, table"}}})
    frames = FrameStore(mem, Path(str(db) + "-frames"), key=SAMPLE_KEY)
    ws = Watchers(mem, boundaries=b)
    for wid, sentence in (("package", "when a package is on the porch"), ("night", "when someone is on the porch between midnight and 5 am"), ("alone", "when Biscuit has been alone for 5 hours")):
        alert = understand(sentence, mem, now, TZ, {"dog": "Biscuit"})
        ws.save(Watcher(wid, alert.words({"dog": "Biscuit"}), "told", params={**alert.params(), "sentence": sentence, "since": utc_iso(now - timedelta(days=7))}))
    pipe = Pipeline(mem, boundaries=b, household=house, frames=frames, watchers=ws)
    pol = Policy(mem)
    sources = Sources(mem, b, clock=tell)
    docs = Path(str(db) + "-documents")
    docs.mkdir()
    for name, text in DOCUMENTS.items():
        (docs / name).write_text(text)
        os.utime(docs / name, ((now - timedelta(hours=29)).timestamp(),) * 2)
    sources.set_settings("files", enabled=True, config={"folder": str(docs)})
    sources.sync("files")

    plants = PlantWatcher(mem, boundaries=b, watchers=ws, clock=tell)
    monstera = plants.save("Monstera", "living", water_every_days=7)
    basil = plants.save("Basil", "kitchen", water_every_days=3)

    start = now - timedelta(days=9)
    pics, door = ImageSharing(mem), Door(mem, pol, ImageSharing(mem), tell)
    hermes, _ = pol.add_grant("Hermes", access={"*": ["presence", "activities", "pets", "objects", "audio", "plants"]}, detail="full", history_hours=24, now=start)
    claude, _ = pol.add_grant("Claude", access={"living": ["pets", "objects"], "kitchen": ["objects", "food"], "porch": ["objects"]}, history_hours=48, now=start)
    cloud, _ = pol.add_grant("Holiday planner", kinds=["presence"], detail="aggregate", history_hours=0, now=start)
    pics.set_cameras(hermes.id, ["porch"])
    sources.set_rules(hermes.id, {"files": "send"})
    api = AgentAPI(mem, pol, clock=tell, tz=TZ, boundaries=b, frames=frames, pictures=pics, sources=sources, plants=plants, door=door)
    claude_wants = dict(kinds=["presence", "activities"], rooms=["living room"], hours=3,
                        reason="You asked me to dim the lights when a film starts. To do that I need to know when someone is watching TV.")

    todo: List[Tuple[datetime, int, Callable[[datetime], Any]]] = []
    rng = random.Random(11)
    today = now.astimezone(TZ).date()

    def at(day: date, hhmm: str, jitter: float = 0) -> datetime:
        h, m = map(int, hhmm.split(":"))
        return datetime.combine(day, dtime(h, m), TZ).astimezone(timezone.utc) + timedelta(minutes=jitter)

    def look(cam: str, scene: Dict[str, Any], ts: datetime, with_picture: bool) -> None:
        room, hour = dict((c, r) for c, _, r in CAMERAS)[cam], ts.astimezone(TZ).hour
        for i in range(7):             # an object has to be missed six times before it counts as gone
            t = ts + timedelta(seconds=10 * i)
            img = picture(room, scene, f"{t.astimezone(TZ):%b %-d  %-I:%M %p}", night=hour < 6 or hour >= 22) if with_picture and i < 2 else None
            pipe.process_scene(cam, normalize(scene), t, image=img)

    for back in range(7, -1, -1):
        day = today - timedelta(days=back)
        lines = list(WEEKEND if back and day.weekday() >= 5 else OUT if back in (1, 2, 5) else WEEKDAY) + NIGHT
        if back == 0:
            lines = [x for x in lines if x[0] not in {t for t, *_ in ONLY_TODAY}] + ONLY_TODAY
        # The whole day runs a little early or late, and so does each part of it.
        drift = rng.uniform(-9, 9) if back else 0
        for hhmm, cam, scene in lines:
            ts = at(day, hhmm, drift + (rng.uniform(-.7, .7) if back else 0))
            todo.append((ts, 0, lambda t, c=cam, s=scene, p=back < 3: look(c, s, t, p)))
    audio = AudioIngest(mem, boundaries=b, watchers=ws)
    todo += [(at(today, "11:31"), 1, lambda t: audio.process_event(AudioEvent("doorbell", 0.94, "porch", t))),
             (at(today, "13:08"), 1, lambda t: audio.process_event(AudioEvent("baby_crying", 0.89, "living", t)))]
    todo += [(at(today - timedelta(days=n), "18:30"), 1, lambda t, p=p: plants.watered(p.id, t)) for p, n in ((monstera, 8), (basil, 4), (basil, 1))]
    for hhmm, ask in (
            ("07:46", lambda t: api.who_is_home(hermes)), ("08:21", lambda t: api.recent_events(hermes, hours=2)),
            ("11:36", lambda t: api.recent_events(hermes, hours=1, room="porch")), ("11:36", lambda t: api.picture(hermes, "porch")),
            ("12:34", lambda t: api.pets_status(claude)), ("12:35", lambda t: api.who_is_home(claude)), ("15:03", lambda t: api.who_is_home(cloud)),
            ("17:54", lambda t: api.where_is(hermes, "keys")), ("18:31", lambda t: api.where_is(claude, "keys")),
            ("19:58", lambda t: api.pets_status(hermes)), ("20:12", lambda t: api.search_documents(hermes, "daycare closed")),
            ("20:30", lambda t: api.recent_events(hermes, hours=11, room="living room")), ("20:40", lambda t: api.request_access(claude, **claude_wants))):
        def asks(t: datetime, f=ask) -> None:
            mem.db.execute("UPDATE state SET updated=?", (clock["t"].strftime("%Y-%m-%dT%H:%M:%SZ"),))      # the cameras are on
            f(t)
        todo.append((at(today, hhmm), 2, asks))
        # Most of it they ask every day, at about the same time.
        if hhmm in ("07:46", "15:03", "17:54", "12:34"):
            todo += [(at(today - timedelta(days=back), hhmm, rng.uniform(-14, 14)), 2, asks) for back in range(7, 0, -1) if hhmm != "12:34" or back in (2, 5)]
    # The alerts that go by the clock, with the cameras on.
    todo += [(at(today - timedelta(days=back), f"{hour:02d}:58"), 2, lambda t: (mem.db.execute("UPDATE state SET updated=?", (utc_iso(t),)), ws.check(t))) for back in range(7, -1, -1) for hour in range(7, 21)]
    for ts, _, do in sorted(todo, key=lambda x: (x[0], x[1])):
        if ts <= now:
            clock["t"] = ts + timedelta(seconds=40)
            do(ts)
    clock["t"] = now
    for cam, scene in ((c, next(s for t, x, s in reversed(sorted(WEEKDAY + ONLY_TODAY, key=lambda v: v[0])) if x == c and t <= "20:41")) for c, _, _ in CAMERAS):
        pipe.process_scene(cam, normalize(scene), now - timedelta(seconds=5))

    workouts = WorkoutStore(mem, frames, boundaries=b)
    reps = [{"n": n, "t": n * 2100, "bottom_t": n * 2100 - 900, "depth": 65 if n == 7 else 95, "rom": 55 if n == 7 else 85,
             "flags": [{"id": "shallow", "say": "Not deep enough: lower your hips", "joints": [23, 25, 27], "value": 65}] if n == 7 else []} for n in range(1, 9)]
    set_id = workouts.save({"summary": {"exercise": "squat", "count": 8, "form": 88, "seconds": 16.8, "pose_coverage": 0.98,
                                        "issues": [{"id": "shallow", "say": "Not deep enough: lower your hips", "reps": [7]}], "reps": reps, "version": "sample-1"}},
                           camera_id="living", now=at(today, "16:20"))
    mem.db.execute("UPDATE workout_sets SET status='done', seen_as='squat', seen_model='LFM3-VL-2B-GGUF', coach=?, coach_model='LFM3-VL-2B-GGUF' WHERE id=?",
                   ("Seven of your eight squats hit full depth at 2.1 seconds each. Rep 7 stayed shallow, so sit slightly deeper into your hips.", set_id))
    for word, truth in (("package", "package"), ("keys", "keys"), ("dog", "dog")):
        e = mem.db.execute("SELECT e.observation_id, e.camera_id FROM events e JOIN frames f ON f.observation_id=e.observation_id WHERE e.subject=? "
                           "AND e.kind LIKE '%appeared' LIMIT 1", (word,)).fetchone()
        if e:
            frames.label(e["observation_id"], e["camera_id"], "pet" if word == "dog" else "object", word, truth, now=now)
    for flag in ("rules_seen", "setup_done"):
        mem.set_meta(flag, True)
    mem.db.commit()
    return mem


# ---------------------------------------------------------------- while it runs

def see_it_drawn(bridge: Bridge) -> None:
    """For a look right now, the made-up cameras draw what they'd see. One you connect yourself works for real."""
    real, made_up = bridge.view, {c[0] for c in CAMERAS}

    async def view(cid: str) -> Tuple[bytes, datetime]:
        if cid not in made_up or not bridge.memory.source(cid).enabled:
            return await real(cid)
        t = bridge.clock()
        s = next(x for x in bridge.memory.now([cid], t))
        scene = S(s["people"], *s["activities"], pets=tuple(s["pets"]), things=tuple(s["objects"]))
        return picture(s["room"], scene, t.astimezone(TZ).strftime("%a %-I:%M %p")), t
    bridge.view = view


async def keep_going(app, now: Callable[[], datetime], still: bool) -> None:
    """Cameras keep checking in, Claude acts on your answer at the door, and small things happen."""
    house = app.state.house
    pipe, mem = house.pipe, house.memory
    living = S(2, "watching tv", pets=(DOG("lying on the rug"),), things=(KEYS("bookshelf"),))
    alone = S(1, "watching tv", pets=(DOG("lying on the rug"),), things=(KEYS("bookshelf"),))
    script = [("living", alone), ("kitchen", S(1, "getting a glass of water")), None, ("kitchen", S()), ("living", living), None, None,
              ("living", S(2, "watching tv", things=(KEYS("bookshelf"),))), ("kitchen", S(0, pets=(DOG("drinking water"),))), None,
              ("kitchen", S()), ("living", living), None, None]
    answered, step = False, 0
    while True:
        t = now()
        mem.db.execute(f"UPDATE state SET updated=? WHERE camera_id IN ({','.join('?' * len(CAMERAS))})", (t.strftime("%Y-%m-%dT%H:%M:%SZ"), *(c[0] for c in CAMERAS)))
        mem.db.commit()
        q = mem.db.execute("SELECT status FROM access_requests WHERE grant_id='claude' ORDER BY id LIMIT 1").fetchone()
        if not answered and q and q["status"] != "open":
            answered = True
            await asyncio.sleep(1.2)
            house.api.who_is_home(house.policy.grant("claude"), "living room")
        if not still and step % 5 == 4:
            line = script[(step // 5) % len(script)]
            if line:
                for i in range(4):
                    pipe.process_scene(line[0], normalize(line[1]), t + timedelta(seconds=i))
        step += 1
        await asyncio.sleep(3)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=8090)
    ap.add_argument("--db", default=str(Path(os.environ.get("TMPDIR", "/tmp")) / "vestibule-sample.db"))
    ap.add_argument("--model", default=os.environ.get("VLM_MODEL") or "LFM3-VL-2B-GGUF")
    ap.add_argument("--still", action="store_true", help="nothing moves while you look (for screenshots)")
    ap.add_argument("--lan", action="store_true", help="let agents on other computers on your network connect to the sample")
    ap.add_argument("--phone", action="store_true", help="also answer on your home network over HTTPS, to try it on your phone")
    ap.add_argument("--agent-port", type=int, help="for agents (default: 8765, or the next free one)")
    ap.add_argument("--empty", action="store_true", help="a new home instead: no cameras, no agents, nothing recorded")
    a = ap.parse_args()
    os.environ.setdefault("VESTIBULE_SECRETS", a.db + "-secrets.json")      # whatever you type here stays with the sample
    shift = evening() - datetime.now(timezone.utc)
    now = lambda: datetime.now(timezone.utc) + shift  # noqa: E731
    if a.empty:
        for f in (a.db, a.db + "-wal", a.db + "-shm"):
            Path(f).unlink(missing_ok=True)
        mem = Memory(Path(a.db))
    else:
        mem = build(Path(a.db), now())
    b = Boundaries(mem, TZ)
    vlm = VLMConfig.from_env()
    vlm.model = a.model
    pipe = Pipeline(mem, vlm, boundaries=b, household=Household(mem), frames=FrameStore(mem, Path(a.db + "-frames"), key=SAMPLE_KEY), watchers=Watchers(mem, boundaries=b))
    app = build_app(Bridge(pipe, clock=now), boundaries=b, llm=LLMConfig(base_url=vlm.base_url, model=a.model), clock=now)      # a camera you connect to it is watched for real
    if not a.empty:
        see_it_drawn(app.state.house.bridge)
    # Agents can be let in here too: try Hermes or Claude on a made-up home before giving them yours.
    from vestibule import phone, ports
    from vestibule.mcp_server import build_server
    from vestibule.resident import _lan_ip
    house, home_ip = app.state.house, _lan_ip()
    host, ip = ("0.0.0.0", home_ip) if a.lan else ("127.0.0.1", "127.0.0.1")
    agent_port = ports.pick(mem, "agents", 8765, a.agent_port, host, avoid=(a.port,))
    os.environ["VESTIBULE_MCP_URL"] = f"http://{ip}:{agent_port}/mcp"
    mcp = build_server(mem, house.policy, api=house.api, host=host, port=agent_port, public_url=f"http://{ip}:{agent_port}")
    main_, others = phone.listener(app, host="127.0.0.1", port=a.port), [phone.listener(mcp.streamable_http_app(), host=host, port=agent_port)]
    if a.phone:
        phone_port = ports.pick(mem, "phones", 8443, avoid=(a.port, agent_port))
        os.environ["VESTIBULE_PHONE_URL"] = f"https://{home_ip}:{phone_port}"
        others.append(phone.https(app, phone_port, *phone.ensure_cert(Path(a.db + "-certs"), home_ip)))

    async def run() -> None:
        jobs = [] if a.empty else [asyncio.create_task(keep_going(app, now, a.still))]
        print(f"Sample home at http://localhost:{a.port}/  (made up, stored in {a.db})\nAgents connect to http://{ip}:{agent_port}/mcp", flush=True)
        if a.phone:
            print(f"On your phone: {os.environ['VESTIBULE_PHONE_URL']}/signin#{house.devices.new_code('', now())}  (works once, for ten minutes)", flush=True)
        await phone.together(main_, *others)
        for j in jobs:
            j.cancel()

    asyncio.run(run())
    return 0


if __name__ == "__main__":
    sys.exit(main())
