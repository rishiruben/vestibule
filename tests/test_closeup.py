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
        if prompt == NAME_PROMPT:   # one answer for every look, or one list per look
            if self.names and isinstance(self.names[0], list):
                return {"items": self.names.pop(0) if len(self.names) > 1 else self.names[0]}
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
    model = FakeModel(lists=[[], ["person", "wallet"], [], ["wallet"]], names=["wallet"],
                      present={"wallet": [0.9, 0.9, 0.1], "person": [0.9]})   # asked directly, someone really is there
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
                                                          Change("object_appeared", "laptop", "close-up", after="dresser"),
                                                          Change("object_appeared", "jewelry box", "close-up", after="dresser")])
    subjects = {c.subject: c for c in out.changes}
    assert "wallet" in subjects and "mouse" not in subjects
    tags = {e["subject"]: e["tags"] for e in m.events()}
    assert "valuables" not in tags["laptop"]                                    # everyday things stay findable
    assert "valuables" in tags["jewelry box"]                                   # a valuable: recorded, withheld from agents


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


def test_a_person_imagined_in_an_empty_room_does_not_keep_the_spot_waiting():
    # The describer says the room is empty; the close-up list says "person" (a stool, a coat). Asked
    # directly, the model says no one's there, so the spot is judged now instead of set aside again.
    model = FakeModel(lists=[[], ["person", "wallet"]], names=["wallet"], present={"person": [0.1], "wallet": [0.9, 0.9, 0.1]})
    cl = Closeups(model, prob=model.prob)
    asyncio.run(cl.observe("k", room(), EMPTY, T0))
    out = asyncio.run(cl.observe("k", room(wallet=True), EMPTY, T0 + timedelta(seconds=30)))
    assert [(c.kind, c.subject) for c in out] == [("object_appeared", "wallet")] and not cl.cams["k"].waiting


def table(laptop=False, dresser_laptop=False, w=1920, h=1080) -> bytes:
    """A wide view with a coffee table close by and a light dresser far away."""
    im = Image.new("RGB", (w, h), (196, 190, 180))
    d = ImageDraw.Draw(im)
    d.rectangle([300, 600, 540, 720], fill=(190, 150, 105))             # the dresser, light wood
    d.rectangle([40, 820, 420, 900], fill=(120, 80, 60))                # the coffee table
    if laptop:
        d.rectangle([120, 835, 240, 870], fill=(200, 202, 206))         # a closed laptop on the coffee table
    if dresser_laptop:
        d.rectangle([330, 612, 395, 619], fill=(185, 185, 185))         # the same laptop lying flat, seen edge-on
    out = io.BytesIO()
    im.save(out, format="JPEG", quality=92)
    return out.getvalue()


def test_a_thin_low_contrast_change_far_away_is_still_a_spot():
    """A laptop laid flat on a light dresser across the room: a 65 x 7 px strip, 28 grey levels off the wood.
    At the old comparison size its change blurred away below the threshold."""
    from vestibule.closeup import MIN_BOX, changed, spots
    a, b = small(table()), small(table(dresser_laptop=True))
    boxes = [bx for bx in spots(changed(a, b)) if (bx[2] - bx[0]) * (bx[3] - bx[1]) >= MIN_BOX]
    sx = a.width / 1920
    assert any(bx[0] <= 360 * sx <= bx[2] and bx[1] <= 615 * sx <= bx[3] for bx in boxes), boxes


def test_a_removal_is_checked_against_more_than_the_first_missing_name():
    # The before-list names the laptop third; the first two "missing" names are just the model wording
    # things differently. Each is checked until one is surely gone.
    model = FakeModel(lists=[["headphones", "mouse", "laptop"], ["sunglasses", "charger"]], names=[],
                      present={"headphones": [0.2, 0.3], "mouse": [0.1, 0.2], "laptop": [0.85, 0.1, 0.05]})
    cl = Closeups(model, prob=model.prob)
    asyncio.run(cl.observe("k", table(laptop=True), EMPTY, T0))
    out = asyncio.run(cl.observe("k", table(), EMPTY, T0 + timedelta(seconds=20)))
    assert [(c.kind, c.subject) for c in out] == [("object_gone", "laptop")]


def test_an_item_that_left_one_spot_and_probably_turned_up_at_another_was_moved():
    # The laptop surely left the coffee table. Later a flat thing appears on the dresser that the model
    # thinks is likely a laptop on both close-ups (0.7 and 0.6: not sure enough on its own). Together: moved.
    model = FakeModel(lists=[["laptop"], [], ["vase"], ["vase", "laptop"]], names=[[], ["laptop", "tablet"]],
                      present={"laptop": [0.9, 0.1, 0.1, 0.7, 0.6, 0.1, 0.1, 0.6], "tablet": [0.5]})
    model.furniture = "coffee table"
    cl = Closeups(model, prob=model.prob)
    asyncio.run(cl.observe("k", table(laptop=True), EMPTY, T0))
    gone = asyncio.run(cl.observe("k", table(), EMPTY, T0 + timedelta(seconds=20)))
    assert [(c.kind, c.subject, c.before) for c in gone] == [("object_gone", "laptop", "coffee table")]
    model.furniture = "dresser"
    out = asyncio.run(cl.observe("k", table(dresser_laptop=True), EMPTY, T0 + timedelta(seconds=40)))
    assert [(c.kind, c.subject, c.before, c.after) for c in out] == [("object_moved", "laptop", "coffee table", "dresser")]
    assert not cl.questions


def test_two_findings_that_are_unsure_alone_but_agree_become_a_question_not_a_fact():
    # Coffee table: the list had a laptop before and not after; asked, the model leans yes before (0.6, short
    # of sure) and no after. Dresser: the list now has a laptop; asked, the model leans maybe (0.35). Two unsure
    # answers can share one mistake (a wallet and a camera both called "mouse"), so nothing is recorded: the
    # dresser becomes a question with the laptop offered first.
    model = FakeModel(lists=[["laptop", "dish"], ["dish"], ["vase"], ["vase", "laptop"]], names=[[], ["laptop"]],
                      present={"laptop": [0.6, 0.6, 0.1, 0.1, 0.35, 0.2, 0.1]})
    model.furniture = "coffee table"
    cl = Closeups(model, prob=model.prob)
    asyncio.run(cl.observe("k", table(laptop=True), EMPTY, T0))
    assert asyncio.run(cl.observe("k", table(), EMPTY, T0 + timedelta(seconds=20))) == []
    model.furniture = "dresser"
    assert asyncio.run(cl.observe("k", table(dresser_laptop=True), EMPTY, T0 + timedelta(seconds=40))) == []
    (q,) = cl.questions
    assert q.candidates[0][0] == "laptop" and q.place == "dresser" and q.image


def test_a_half_seen_arrival_is_asked_about_once_its_item_is_seen_leaving_elsewhere():
    # Dresser first: probably a laptop (0.35), too unsure to ask. Then the coffee table: the laptop surely
    # left it. Now it's worth asking about the dresser, with its close-up, laptop first. Still not a fact.
    model = FakeModel(lists=[["vase"], ["vase", "laptop"], ["laptop"], []], names=[["laptop"], []],
                      present={"laptop": [0.35, 0.2, 0.1, 0.1, 0.9, 0.1, 0.05]})
    model.furniture = "dresser"
    cl = Closeups(model, prob=model.prob)
    asyncio.run(cl.observe("k", table(laptop=True), EMPTY, T0))
    assert asyncio.run(cl.observe("k", table(laptop=True, dresser_laptop=True), EMPTY, T0 + timedelta(seconds=20))) == []
    assert not cl.questions
    model.furniture = "coffee table"
    out = asyncio.run(cl.observe("k", table(dresser_laptop=True), EMPTY, T0 + timedelta(seconds=40)))
    assert [(c.kind, c.subject) for c in out] == [("object_gone", "laptop")]
    (q,) = cl.questions
    assert q.candidates[0][0] == "laptop" and q.place == "dresser" and q.image and q.ts == T0 + timedelta(seconds=20)


def test_an_unsure_finding_on_its_own_records_nothing():
    model = FakeModel(lists=[["vase"], ["vase", "laptop"]], names=["laptop"], present={"laptop": [0.35, 0.2, 0.1]})
    cl = Closeups(model, prob=model.prob)
    asyncio.run(cl.observe("k", table(), EMPTY, T0))
    assert asyncio.run(cl.observe("k", table(dresser_laptop=True), EMPTY, T0 + timedelta(seconds=20))) == []
    assert not cl.questions
    later = T0 + timedelta(hours=2)        # long after: an old half-sighting doesn't pair with a new removal
    assert cl._recently(cl.cams["k"].appeared, "laptop", later) is None


def test_where_uses_the_close_up_and_the_residents_words_for_the_room():
    # The household profile's description of the view goes into the "what furniture is it on" question,
    # and the model sees the close-up as well as the whole room.
    from vestibule.household import Household
    m = Memory(); m.add_camera("k", "Kitchen cam", "kitchen")
    h = Household(m)
    h.save_profile({"cameras": {"k": {"in_view": "a dresser against the far wall and a coffee table"}}})
    model = FakeModel(lists=[[], ["wallet"]], names=["wallet"], present={"wallet": [0.95, 0.9, 0.05]}, furniture="dresser")
    seen = []
    orig = model.__call__

    async def ask(images, prompt):
        if "What piece of furniture" in prompt:
            seen.append((len(images), prompt))
        return await orig(images, prompt)
    cl = Closeups(ask, prob=model.prob)
    Pipeline(m, VLMConfig(), household=h, closeups=cl)
    asyncio.run(cl.observe("k", room(), EMPTY, T0))
    out = asyncio.run(cl.observe("k", room(wallet=True), EMPTY, T0 + timedelta(seconds=30)))
    assert [(c.subject, c.after) for c in out] == [("wallet", "dresser")]
    assert seen and seen[0][0] == 2 and "a dresser against the far wall and a coffee table" in seen[0][1]


def test_something_that_just_left_another_spot_is_among_the_guesses_at_a_new_spot():
    # The model calls the flat thing on the dresser "a book" and never says laptop. But a laptop just left the
    # coffee table (leaning yes, not sure), so it's asked about too, and offered first in the question.
    model = FakeModel(lists=[["laptop"], [], ["vase"], ["vase", "book"]], names=[[], ["book"]],
                      present={"laptop": [0.7, 0.7, 0.1, 0.1, 0.4], "book": [0.45, 0.4, 0.1, 0.1]})
    model.furniture = "coffee table"
    cl = Closeups(model, prob=model.prob)
    asyncio.run(cl.observe("k", table(laptop=True), EMPTY, T0))
    asyncio.run(cl.observe("k", table(), EMPTY, T0 + timedelta(seconds=20)))
    model.furniture = "dresser"
    assert asyncio.run(cl.observe("k", table(dresser_laptop=True), EMPTY, T0 + timedelta(seconds=40))) == []
    assert "Is there a laptop in this close-up?" in model.asked[-12:]
    (q,) = cl.questions
    assert q.candidates[0][0] == "laptop" and "book" in [n for n, _ in q.candidates]
    assert q.meta["note"] == "It may be the laptop that just went missing from another spot."   # unsure removal: no place


def test_an_imagined_item_barely_there_before_does_not_count_as_gone():
    # 0.76 "there before": the old bar let an imagined mouse on a coffee table count as gone.
    model = FakeModel(lists=[["mouse"], []], names=[], present={"mouse": [0.76, 0.76, 0.1, 0.1]})
    cl = Closeups(model, prob=model.prob)
    asyncio.run(cl.observe("k", table(laptop=True), EMPTY, T0))
    assert asyncio.run(cl.observe("k", table(), EMPTY, T0 + timedelta(seconds=20))) == []


def test_every_likely_removal_is_remembered_not_just_the_first_one_listed():
    # The before-list says "mouse, laptop": the mouse is imagined, the laptop is real. Both lean "gone";
    # the laptop must still be there to pair with the dresser later.
    model = FakeModel(lists=[["mouse", "laptop"], []], names=[], present={"mouse": [0.76, 0.76, 0.2, 0.1], "laptop": [0.78, 0.78, 0.1, 0.05]})
    model.furniture = "coffee table"
    cl = Closeups(model, prob=model.prob)
    asyncio.run(cl.observe("k", table(laptop=True), EMPTY, T0))
    assert asyncio.run(cl.observe("k", table(), EMPTY, T0 + timedelta(seconds=20))) == []
    assert {g[0] for g in cl.cams["k"].gone} == {"mouse", "laptop"}


def test_fixtures_are_never_guesses():
    assert list_diff(["faucet", "bowl"], ["mug", "potted plant"]) == (False, ["mug"], ["bowl"])


class Finds:
    """Stands in for close-ups: it finds what it's told to."""
    places = strong_prob = None

    def __init__(self):
        self.questions, self.next = [], []

    def see(self, *a, **k):
        pass

    async def observe(self, *a):
        out, self.next = self.next, []
        return out


def test_what_close_ups_find_is_in_view_until_they_see_it_go():
    """It used to be in view never, so "where are my keys?" always added that they weren't, and nothing was ever
    still on the porch."""
    from datetime import timezone

    from vestibule.answers import answer
    from vestibule.boundaries import Boundaries
    from vestibule.changes import Change
    from vestibule.ingest import Pipeline
    from vestibule.memory import Memory
    from vestibule.policy import Policy, PolicyView
    from vestibule.telling import understand
    from vestibule.watchers import Watcher, Watchers
    m, utc = Memory(), timezone.utc
    m.add_camera("p", "Porch", "porch")
    b = Boundaries(m, utc)
    ws, finds = Watchers(m, boundaries=b), Finds()
    pipe = Pipeline(m, boundaries=b, watchers=ws, closeups=finds)
    ws.save(Watcher("p", "p", "told", params=understand("if a package has been on the porch for 2 hours", m, T0, utc).params()))

    def look(minutes, *found, pipe=pipe):
        async def go():
            finds.next, ts = list(found), T0 + timedelta(minutes=minutes)
            pipe.process_scene("p", EMPTY, ts)
            pipe.closeup_tick("p", b"", EMPTY, ts)
            await pipe.drain_closeups()
            ws.check(ts)
        asyncio.run(go())
        return [s["objects"] for s in m.now()][0]
    ask = lambda q, minutes: answer(q, m, now=T0 + timedelta(minutes=minutes), tz=utc).text  # noqa: E731
    assert look(0) == [] and look(1, Change("object_appeared", "package", "front step", after="front step")) == [("package", "front step")]
    assert "last seen" not in ask("Where is the package?", 2)
    assert look(60) == [("package", "front step")] and ws.alerts() == []
    assert look(60, pipe=Pipeline(m, boundaries=b, watchers=ws, closeups=finds)) == [("package", "front step")]      # after a restart
    look(124)
    assert [a["text"] for a in ws.alerts()] == ["The package has been on the porch for 2 hours."]
    # An agent sees it too, unless a house rule keeps it: by its name, or by the moment it was found in.
    g, _ = Policy(m).add_grant("A", kinds=["objects"], detail="full", now=T0)
    look(125, Change("object_appeared", "jewelry box", "bench", after="bench"))
    m.add_events("p", T0 + timedelta(minutes=125), [Change("object_appeared", "toy", "mat", after="mat")], "", [["children"]])
    seen = lambda: [s["objects"] for s in PolicyView(m, g, T0 + timedelta(minutes=126), b.share_filter()).now()][0]  # noqa: E731
    assert len(m.now()[0]["objects"]) == 3 and seen() == [("package", "front step")]
    # Gone, put away in a drawer, or not a word about it for days: not in view.
    assert ("package", "front step") not in look(130, Change("object_gone", "package", before="front step"))
    assert ask("Where is the package?", 131).endswith("It isn’t in view now.")
    assert "scissors" not in str(look(140, Change("object_appeared", "scissors", "drawer (put away)", after="drawer")))
    look(150, Change("object_appeared", "umbrella", "bench", after="bench"))
    assert "umbrella" in str(look(151)) and "umbrella" not in str(look(150 + 49 * 60))
    said = ask("Where is the umbrella?", 151 + 49 * 60)
    assert "last seen on the bench" in said and "in view now" not in said      # nobody saw it go
