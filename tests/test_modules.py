from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from cryptography.fernet import Fernet
from starlette.testclient import TestClient

from vestibule.boundaries import Boundaries
from vestibule.bridge import Bridge
from vestibule.frames import FrameStore
from vestibule.ingest import Pipeline
from vestibule.memory import Memory
from vestibule.modules import load_modules
from vestibule.policy import Policy
from vestibule.scene import normalize
from vestibule.web import build_app

TZ = ZoneInfo("America/New_York")
NOW = datetime(2026, 11, 26, 19, 0, tzinfo=TZ).astimezone(timezone.utc)


def S(people=0, acts=(), pets=(), objects=()):
    return normalize({"people": {"count": people, "activities": list(acts)},
                      "pets": [{"kind": k, "activity": a} for k, a in pets],
                      "objects": [{"name": n, "location": l} for n, l in objects]})


def feed(pipe, cam, scene, start, n=3):
    for i in range(n):
        pipe.process_scene(cam, scene, start + timedelta(seconds=10 * i), image=b"\xff\xd8\xff\xd9")


def test_load_modules_builtins_and_external_manifests(tmp_path):
    mods = {m["id"]: m for m in load_modules([tmp_path])}
    assert mods["rep-coach"]["status"] == "built in"
    assert mods["item-finder"]["route"] == "#items"
    assert mods["watchers"]["route"] == "#watchers"

    (tmp_path / "plant-care").mkdir()
    (tmp_path / "plant-care" / "module.yaml").write_text(
        "id: plant-care\nname: Plant care\ndoes: Track watering.\nreads:\n  - objects\nmodel: local-vlm\n",
        encoding="utf-8",
    )
    (tmp_path / "meal-log").mkdir()
    (tmp_path / "meal-log" / "module.json").write_text(
        '{"id": "meal-log", "name": "Meal log", "does": "Log meals.", "reads": ["food"]}',
        encoding="utf-8",
    )
    (tmp_path / "bad-mod").mkdir()
    (tmp_path / "bad-mod" / "module.yaml").write_text("id: BAD ID\nreads: [invalid]\n", encoding="utf-8")

    mods2 = {m["id"]: m for m in load_modules([tmp_path])}
    assert "plant-care" in mods2 and "meal-log" in mods2 and "bad-mod" not in mods2


def test_items_pets_quick_confirm_and_ui_routes(tmp_path):
    m = Memory()
    m.add_camera("kitchen", "Kitchen cam", "kitchen")
    m.add_camera("living", "Living cam", "living room")
    b = Boundaries(m, TZ)
    frames = FrameStore(m, tmp_path / "frames", key=Fernet.generate_key())
    pipe = Pipeline(m, boundaries=b, frames=frames)

    t0 = NOW - timedelta(minutes=20)
    feed(pipe, "kitchen", S(objects=[("keys", "counter")]), t0)
    feed(pipe, "kitchen", S(), t0 + timedelta(minutes=5), 6)
    feed(pipe, "living", S(pets=[("dog", "sleeping")], objects=[("keys", "coffee table")]), NOW - timedelta(minutes=1))

    c = TestClient(build_app(Bridge(pipe), start_bridge=False, policy=Policy(m), boundaries=b, clock=lambda: NOW))

    mods = {x["id"]: x for x in c.get("/api/modules").json()["modules"]}
    assert mods["rep-coach"]["status"] == "built in"

    items = c.get("/api/items?q=keys").json()
    assert any(x["room"] == "living room" for x in items["visible"])
    assert any(t["kind"] == "cross_room_move" and t["from_room"] == "kitchen" and t["to_room"] == "living room"
               for t in items["trail"])

    pets = c.get("/api/pets").json()
    assert pets["now"][0]["pet"] == "dog"

    qc = c.get("/api/home/quick-confirm").json()
    assert qc["remaining"] >= 1 and len(qc["items"]) <= 3

    html = c.get("/").text
    assert 'href="#items"' in html and 'href="#watchers"' in html
    assert "Test boundaries" in html and "allowlist" in html
