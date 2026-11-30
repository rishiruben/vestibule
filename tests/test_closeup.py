"""Close-ups: a small change in a wide view gets a closer look, and the answers become ordinary events."""
import asyncio
import io
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from PIL import Image, ImageDraw

from vestibule.boundaries import Boundaries
from vestibule.bridge import Bridge
from vestibule.closeup import (CHECK_PROMPT, DRAWER_Q, GATE_AREA, LIST_PROMPT, NAME_PROMPT, Closeups, changed_area,
                               item_list, list_diff, small)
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
    """Answers close-up questions from a script, and records what it was asked.

    `present` gives, per item, the confidence for each yes/no check in the order they're asked."""

    def __init__(self, lists=None, present=None, names=None, furniture="kitchen island", drawer=None, action=None):
        self.lists = list(lists or [])
        self.present = {k: list(v) for k, v in (present or {}).items()}
        self.names = names or []
        self.furniture, self.drawer, self.action = furniture, drawer, action
        self.asked = []

    async def __call__(self, images, prompt):
        self.asked.append(prompt.split(".")[0])
        if prompt == LIST_PROMPT:
            return {"items": self.lists.pop(0) if self.lists else []}
        if prompt == NAME_PROMPT:
            return {"items": self.names}
        if "What piece of furniture" in prompt:
            return {"furniture": self.furniture}
        return self.action

    async def prob(self, images, question):
        self.asked.append(question)
        if question == DRAWER_Q:
            return self.drawer
        item = question[len("Is there a "):].split(" in this")[0]
        seq = self.present.get(item, [])
        return seq.pop(0) if seq else 0.0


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
    # The list says "mouse"; asked one by one, the model is sure only of "wallet" (on both crops) and it
    # wasn't there before. The bowl was surely there before and surely isn't now.
    model = FakeModel(lists=[["notepad", "bowl"], ["notepad", "mouse"]], names=["wallet", "mouse", "phone"],
                      present={"bowl": [0.95, 0.1], "mouse": [0.3], "wallet": [0.9, 0.92, 0.1], "phone": [0.2]})
    cl = Closeups(model, prob=model.prob)
    assert asyncio.run(cl.observe("k", room(), EMPTY, T0)) == []
    asyncio.run(cl.observe("k", room(wallet=True, person_at=900), SOMEONE, T0 + timedelta(seconds=10)))
    out = asyncio.run(cl.observe("k", room(wallet=True), EMPTY, T0 + timedelta(seconds=40)))
    kinds = {(c.kind, c.subject, c.after or c.before) for c in out}
    assert ("object_appeared", "wallet", "kitchen island") in kinds
    assert ("object_gone", "bowl", "kitchen island") in kinds
    assert not cl.questions
    before = len(model.asked)
    assert asyncio.run(cl.observe("k", room(wallet=True), EMPTY, T0 + timedelta(seconds=70))) == []
    assert len(model.asked) == before                                           # accounted for: not asked again


def test_when_no_name_is_sure_it_asks_instead_of_guessing():
    model = FakeModel(lists=[["notepad"], ["notepad", "mouse"]], names=["wallet", "remote control"],
                      present={"mouse": [0.57, 0.6, 0.1], "wallet": [0.35], "remote control": [0.44]})
    cl = Closeups(model, prob=model.prob)
    asyncio.run(cl.observe("k", room(), EMPTY, T0))
    out = asyncio.run(cl.observe("k", room(wallet=True), EMPTY, T0 + timedelta(seconds=30)))
    assert not [c for c in out if c.kind == "object_appeared"]                  # nothing recorded on a guess
    (q,) = cl.questions
    assert q.kind == "object" and q.place == "kitchen island" and q.image
    assert [n for n, _ in q.candidates] == ["mouse", "remote control", "wallet"]


def test_a_speck_the_wider_view_shows_nothing_at_is_not_worth_asking_about():
    model = FakeModel(lists=[[], []], names=["small pebble", "coin"], present={"small pebble": [0.52, 0.27], "coin": [0.51]})
    cl = Closeups(model, prob=model.prob)
    asyncio.run(cl.observe("k", room(), EMPTY, T0))
    assert asyncio.run(cl.observe("k", room(wallet=True), EMPTY, T0 + timedelta(seconds=30))) == []
    assert not cl.questions


def test_a_difference_between_two_descriptions_must_hold_up_to_a_confidence_check():
    # The lists differ by chance; asked directly, the model is unsure the "sunglasses" are there at all.
    model = FakeModel(lists=[["tablet"], ["sunglasses"]], names=[], present={"sunglasses": [0.1], "tablet": [0.9, 0.85]})
    cl = Closeups(model, prob=model.prob)
    asyncio.run(cl.observe("k", room(), EMPTY, T0))
    assert asyncio.run(cl.observe("k", room(wallet=True), EMPTY, T0 + timedelta(seconds=30))) == []
    assert not cl.questions


def test_a_person_in_the_close_up_means_try_again_later():
    model = FakeModel(lists=[[], ["person", "wallet"], [], ["wallet"]], names=["wallet"], present={"wallet": [0.9, 0.9, 0.1]})
    cl = Closeups(model, prob=model.prob)
    asyncio.run(cl.observe("k", room(), EMPTY, T0))
    assert asyncio.run(cl.observe("k", room(wallet=True), EMPTY, T0 + timedelta(seconds=30))) == []
    assert cl.cams["k"].waiting                                                 # set aside while someone's in it...
    out = asyncio.run(cl.observe("k", room(wallet=True), EMPTY, T0 + timedelta(seconds=60)))
    assert [(c.kind, c.subject) for c in out] == [("object_appeared", "wallet")]   # ...and looked at again


def test_nothing_counts_as_gone_while_someone_could_be_standing_in_front_of_it():
    # A lasting change away from where the person is moving; the close-up no longer shows the cushion,
    # but it may only be hidden behind them. Removals wait for an empty room.
    model = FakeModel(lists=[["cushion"], []] * 4, names=[], present={"cushion": [0.95, 0.1] * 4})
    cl = Closeups(model, prob=model.prob)
    asyncio.run(cl.observe("k", room(), EMPTY, T0))
    outs = [asyncio.run(cl.observe("k", room(wallet=True, person_at=100), SOMEONE, T0 + timedelta(seconds=10 * i)))
            for i in range(1, 5)]
    assert not [c for o in outs for c in o if c.kind == "object_gone"]


def test_a_person_the_model_also_saw_in_the_empty_room_is_checked_before_giving_up():
    model = FakeModel(lists=[["person", "notepad"], ["person", "notepad", "wallet"]], names=["wallet"],
                      present={"person": [0.1], "wallet": [0.9, 0.9, 0.1]})
    cl = Closeups(model, prob=model.prob)
    asyncio.run(cl.observe("k", room(), EMPTY, T0))
    out = asyncio.run(cl.observe("k", room(wallet=True), EMPTY, T0 + timedelta(seconds=30)))
    assert [(c.kind, c.subject) for c in out] == [("object_appeared", "wallet")]


def test_stops_at_drawers_need_a_capable_model_and_a_sure_answer():
    def visit(cl):
        frames = [room(), room(person_at=180), room(person_at=180), room(person_at=180), room()]
        outs = []
        for i, f in enumerate(frames):
            scene = SOMEONE if i in (1, 2, 3) else EMPTY
            outs += asyncio.run(cl.observe("k", f, scene, T0 + timedelta(seconds=3 * i)))
        return outs

    small_model = FakeModel()
    assert visit(Closeups(small_model, prob=small_model.prob)) == [] and DRAWER_Q not in small_model.asked
    action = {"action": "put in", "item": "keys", "place": "top drawer of the dresser"}
    strong = FakeModel(drawer=0.97, action=action)
    out = visit(Closeups(FakeModel(), prob=FakeModel().prob, strong=strong, strong_prob=strong.prob))
    assert [(c.kind, c.subject, c.after) for c in out] == [("object_appeared", "keys", "top drawer of the dresser")]
    unsure = FakeModel(drawer=0.4, action=action)
    assert visit(Closeups(FakeModel(), prob=FakeModel().prob, strong=unsure, strong_prob=unsure.prob)) == []
    unseen = FakeModel(drawer=0.97, action={"action": "put in", "item": "not visible", "place": "top drawer"})
    cl = Closeups(FakeModel(), prob=FakeModel().prob, strong=unseen, strong_prob=unseen.prob)
    assert visit(cl) == [] and cl.questions and cl.questions[0].place == "top drawer"   # saw the drawer, not the item: ask
    assert cl.questions[0].kind == "put_away"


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


def test_close_up_checks_wait_while_the_room_is_being_described():
    from vestibule.vlm import TURNS
    order = []

    async def describe():
        with TURNS:
            order.append("describe starts")
            await asyncio.sleep(0.2)
            order.append("describe done")

    async def closeup_check():
        await asyncio.sleep(0.01)
        await TURNS.background(poll=0.01)
        order.append("close-up check")

    async def both():
        await asyncio.gather(describe(), closeup_check())
    asyncio.run(both())
    assert order == ["describe starts", "describe done", "close-up check"] and TURNS.foreground == 0


def test_close_ups_start_only_once_the_room_is_empty():
    from vestibule.ingest import Pipeline
    from vestibule.memory import Memory
    m = Memory()
    m.add_camera("k", "Kitchen", "kitchen")
    model = FakeModel()
    cl = Closeups(model, prob=model.prob)
    pipe = Pipeline(m, closeups=cl)

    async def tick(scene):
        pipe.closeup_tick("k", room(), scene, T0)
        started = pipe._cl_tasks.get("k")
        await pipe.drain_closeups()
        return started is not None

    assert asyncio.run(tick(SOMEONE)) is False          # someone here: only keep the picture up to date
    assert cl.cams["k"].history
    assert asyncio.run(tick(EMPTY)) is True


def test_with_close_ups_on_room_wide_item_guesses_are_not_shown_as_in_view():
    from vestibule.ingest import Pipeline
    from vestibule.memory import Memory
    m = Memory()
    m.add_camera("k", "Kitchen", "kitchen")
    pipe = Pipeline(m, closeups=Closeups(FakeModel()))
    box = normalize({"summary": "kitchen", "people": {"count": 0}, "objects": [{"name": "box", "location": "wooden shelf"}]})
    for i in range(4):
        pipe.process_scene("k", box, T0 + timedelta(seconds=10 * i))
    (now,) = m.now()
    assert not now.get("objects") and not [e for e in m.events() if e["kind"].startswith("object_")]
