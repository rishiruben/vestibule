"""Close-ups: a small change in a wide view gets a closer look, and the answers become ordinary events."""
import asyncio
import io
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from PIL import Image, ImageDraw

from vestibule.boundaries import Boundaries
from vestibule.bridge import Bridge
from vestibule.closeup import (CHECK_PROMPT, GATE_AREA, LIST_PROMPT, OPEN_PROMPT, Closeups, changed_area, item_list,
                               list_diff, small)
from vestibule.ingest import Pipeline
from vestibule.memory import Memory
from vestibule.privacy import PrivacyError, Provenance
from vestibule.scene import normalize
from vestibule.vlm import VLMConfig, ask_images

T0 = datetime(2026, 11, 29, 17, 0, tzinfo=timezone.utc)
EMPTY = normalize({"summary": "empty kitchen", "people": {"count": 0}})
SOMEONE = normalize({"summary": "a person in the kitchen", "people": {"count": 1, "activities": ["standing"]}})


def room(wallet=False, person_at=None, w=1280, h=720) -> bytes:
    """A wide view: grey walls, a white counter, and optionally a small dark wallet or a person."""
    im = Image.new("RGB", (w, h), (150, 150, 150))
    d = ImageDraw.Draw(im)
    d.rectangle([300, 420, 1000, 520], fill=(235, 235, 235))          # the counter
    if wallet:
        d.rectangle([560, 440, 590, 458], fill=(20, 20, 20))          # 30 x 18 px in a 1280 px frame
    if person_at is not None:
        x = person_at
        d.rectangle([x, 250, x + 60, 640], fill=(30, 40, 160))         # a standing figure
    out = io.BytesIO()
    im.save(out, format="JPEG", quality=92)
    return out.getvalue()


class FakeModel:
    """Answers close-up questions from a script, and records what it was asked."""

    def __init__(self, lists=None, present=None, furniture="kitchen island", opened="none", action=None):
        self.lists = list(lists or [])
        self.present = present or {}
        self.furniture, self.opened, self.action = furniture, opened, action
        self.asked = []

    async def __call__(self, images, prompt):
        self.asked.append(prompt.split(".")[0])
        if prompt == LIST_PROMPT:
            return {"items": self.lists.pop(0) if self.lists else []}
        if prompt.startswith("Is there a"):
            item = prompt[len("Is there a "):].split(" in this")[0]
            answers = self.present.get(item, [False, False])
            return {"present": answers.pop(0) if answers else False}
        if "What piece of furniture" in prompt:
            return {"furniture": self.furniture}
        if prompt == OPEN_PROMPT:
            return {"open": self.opened, "person": True}
        return self.action


def test_the_change_check_notices_a_small_figure_in_a_wide_view_but_not_noise():
    empty, figure = small(room()), small(room(person_at=700))
    assert changed_area(empty, figure) >= GATE_AREA
    assert changed_area(empty, small(room())) < GATE_AREA       # the same view re-encoded: nothing changed
    assert changed_area(None, empty) == 100.0


def test_the_bridge_sends_a_frame_with_someone_small_in_it_to_the_model():
    m = Memory()
    m.add_camera("kitchen", "Kitchen cam", "kitchen")
    pipe = Pipeline(m)

    async def analyze(cid, data, ts):
        return pipe.process_scene(cid, EMPTY, ts)
    b = Bridge(pipe, analyze=analyze)
    b.submit("kitchen", room(), T0)
    asyncio.run(b.process_next())
    # The old whole-picture average barely moves for a small figure; the changed-area check does.
    r = b.submit("kitchen", room(person_at=700), T0 + timedelta(seconds=3))
    assert r["queued"] and not r["unchanged"]
    asyncio.run(b.process_next())
    assert b.submit("kitchen", room(person_at=700), T0 + timedelta(seconds=6))["unchanged"]


def test_an_item_left_behind_is_found_once_the_room_is_empty():
    model = FakeModel(lists=[["notepad", "bowl"], ["notepad", "mouse"]],
                      present={"mouse": [False, True], "bowl": [True, False]})
    cl = Closeups(model)
    out = asyncio.run(cl.observe("k", room(), EMPTY, T0))                       # how the room looks
    assert out == [] and model.asked == []
    asyncio.run(cl.observe("k", room(wallet=True, person_at=900), SOMEONE, T0 + timedelta(seconds=10)))
    assert LIST_PROMPT.split(".")[0] not in model.asked                         # nobody asks while someone's there
    out = asyncio.run(cl.observe("k", room(wallet=True), EMPTY, T0 + timedelta(seconds=40)))
    kinds = {(c.kind, c.subject, c.after or c.before) for c in out}
    assert ("object_appeared", "mouse", "kitchen island") in kinds
    assert ("object_gone", "bowl", "kitchen island") in kinds
    assert "notepad" not in {c.subject for c in out}                            # in both lists: not a change
    before = len(model.asked)
    assert asyncio.run(cl.observe("k", room(wallet=True), EMPTY, T0 + timedelta(seconds=70))) == []
    assert len(model.asked) == before                                           # accounted for: not asked again


def test_a_difference_between_two_descriptions_must_hold_up_to_a_yes_no_check():
    # The model listed a "tablet" before and "sunglasses" after, but asked directly it sees no difference.
    model = FakeModel(lists=[["tablet"], ["sunglasses"]],
                      present={"sunglasses": [True, True], "tablet": [True, True]})
    cl = Closeups(model)
    asyncio.run(cl.observe("k", room(), EMPTY, T0))
    out = asyncio.run(cl.observe("k", room(wallet=True), EMPTY, T0 + timedelta(seconds=30)))
    assert out == []


def test_a_person_in_the_close_up_means_try_again_later():
    model = FakeModel(lists=[[], ["person", "wallet"]])
    cl = Closeups(model)
    asyncio.run(cl.observe("k", room(), EMPTY, T0))
    assert asyncio.run(cl.observe("k", room(wallet=True), EMPTY, T0 + timedelta(seconds=30))) == []
    assert cl.cams["k"].ref_jpeg == room() or cl.cams["k"].ref_small is not None   # reference kept for the retry


def test_stops_at_drawers_need_a_capable_model_and_an_open_drawer():
    def visit(cl):
        frames = [room(), room(person_at=180), room(person_at=180), room(person_at=180), room()]
        outs = []
        for i, f in enumerate(frames):
            scene = SOMEONE if i in (1, 2, 3) else EMPTY
            outs += asyncio.run(cl.observe("k", f, scene, T0 + timedelta(seconds=3 * i)))
        return outs

    small_model = FakeModel()
    assert visit(Closeups(small_model)) == [] and OPEN_PROMPT.split(".")[0] not in small_model.asked
    strong = FakeModel(opened="drawer", action={"action": "put in", "item": "keys", "place": "top drawer of the dresser"})
    out = visit(Closeups(FakeModel(), strong=strong))
    assert [(c.kind, c.subject, c.after) for c in out] == [("object_appeared", "keys", "top drawer of the dresser")]
    nothing_open = FakeModel(opened="none", action={"action": "put in", "item": "keys", "place": "drawer"})
    assert visit(Closeups(FakeModel(), strong=nothing_open)) == []


def test_close_up_findings_go_through_corrections_and_house_rules():
    m = Memory()
    m.add_camera("kitchen", "Kitchen cam", "kitchen")
    b = Boundaries(m, ZoneInfo("America/New_York"))
    from vestibule.household import Household
    h = Household(m)
    m.db.execute("INSERT INTO corrections(camera_id, category, wrong, right, created) VALUES (?,?,?,?,?)",
                 ("kitchen", "object", "mouse", "wallet", "2026-11-29T17:00:00Z"))       # the resident fixed the label once
    pipe = Pipeline(m, boundaries=b, household=h)
    from vestibule.changes import Change
    out = pipe.process_scene("kitchen", EMPTY, T0, extra=[Change("object_appeared", "mouse", "close-up", after="island"),
                                                          Change("object_appeared", "laptop", "close-up", after="dresser")])
    subjects = {c.subject: c for c in out.changes}
    assert "wallet" in subjects and "mouse" not in subjects
    tags = {e["subject"]: e["tags"] for e in m.events()}
    assert "valuables" in tags["laptop"]                                        # a valuable: recorded, withheld from agents


def test_parsing_helpers():
    assert item_list({"items": ["White bowl", {"item": "keys"}, "", "object"]}) == ["white bowl", "keys"]
    assert item_list({"nope": 1}) is None
    assert list_diff(["white bowl", "pen"], ["pen", "black mouse"]) == (False, ["black mouse"], ["white bowl"])
    assert list_diff([], ["person"])[0] is True
    assert CHECK_PROMPT.format(item="wallet").startswith("Is there a wallet")


def test_close_ups_never_go_to_a_remote_model():
    cfg = VLMConfig(base_url="https://api.example.com/v1", model="x")
    with pytest.raises(PrivacyError):
        asyncio.run(ask_images([room()], LIST_PROMPT, provenance=Provenance.HOME, config=cfg))
