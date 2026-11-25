"""The household profile and corrections: a dog in night vision must not be logged as a cat."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from vestibule.household import Household
from vestibule.ingest import Pipeline
from vestibule.memory import Memory
from vestibule.scene import normalize

T0 = datetime(2026, 11, 24, 4, 50, tzinfo=timezone.utc)


def S(pets=(), objects=(), people=0):
    return normalize({"people": {"count": people}, "pets": [{"kind": k, "activity": a, "location": "cushion"} for k, a in pets],
                      "objects": [{"name": n, "location": l} for n, l in objects]})


def setup(profile=None):
    m = Memory()
    m.add_camera("living", "Living room Reolink", "living room")
    h = Household(m)
    if profile is not None:
        h.save_profile(profile)
    return m, h, Pipeline(m, household=h)


def feed(pipe, scenes, start=T0, cam="living"):
    for i, sc in enumerate(scenes):
        pipe.process_scene(cam, sc, start + timedelta(seconds=30 * i))


def subjects(m, prefix="pet_"):
    return [(e["kind"], e["subject"]) for e in m.events() if e["kind"].startswith(prefix)]


def test_profile_is_validated_and_becomes_prompt_context():
    m, h, _ = setup()
    assert h.profile()["set"] is False and h.prompt_context("living") == "" and h.pet_kinds() is None
    p = h.save_profile({"pets": [{"kind": "Puppy", "count": "1", "name": "  Max "}], "people": "2",
                        "cameras": {"living": {"in_view": "white sofa, bookshelf"}, "nope": {"in_view": "x"}},
                        "watch": ["laundry in the dryer", ""]})
    assert p["pets"] == [{"kind": "dog", "count": 1, "name": "Max"}] and p["people"] == 2
    assert set(p["cameras"]) == {"living"} and p["watch"] == ["laundry in the dryer"]
    ctx = h.prompt_context("living")
    assert "1 dog" in ctx and "no cats" in ctx and "white sofa, bookshelf" in ctx and "laundry in the dryer" in ctx
    assert "Max" not in ctx  # names aren't needed by the vision model
    with pytest.raises(ValueError):
        h.save_profile({"people": "lots"})
    assert h.save_profile({"no_pets": True})["no_pets"] is True and h.pet_kinds() == []
    # Pets listed wins over a stray "no pets" tick
    assert h.save_profile({"no_pets": True, "pets": [{"kind": "cat"}]})["no_pets"] is False


def test_one_kind_of_pet_turns_a_flip_flopping_animal_into_one_dog():
    """The real night: the same animal labelled cat, dog, cat, both... Logged as one dog, never a cat."""
    m, h, pipe = setup({"pets": [{"kind": "dog", "count": 1}]})
    feed(pipe, [S([("cat", "resting")])] * 3 + [S([("dog", "resting")])] * 3 + [S([("cat", "resting")])] * 3
         + [S([("dog", "resting"), ("cat", "resting")])] * 2 + [S()] * 4)
    assert subjects(m) == [("pet_appeared", "dog"), ("pet_left", "dog")]


def test_no_pets_drops_animals_and_unset_profile_changes_nothing():
    m, h, pipe = setup({"no_pets": True})
    feed(pipe, [S([("cat", "resting")])] * 4)
    assert subjects(m) == []
    m2, h2, pipe2 = setup()
    feed(pipe2, [S([("cat", "resting")])] * 3)
    assert subjects(m2) == [("pet_appeared", "cat")]


def test_correcting_cat_to_dog_fixes_the_past_the_live_state_and_the_future():
    m, h, pipe = setup()  # no profile: the mistake happens
    feed(pipe, [S([("cat", "resting")])] * 3 + [S([("dog", "resting")])] * 4 + [S([("cat", "lying down")])] * 4)
    assert ("pet_appeared", "cat") in subjects(m) and ("pet_appeared", "dog") in subjects(m)
    cat_event = next(e for e in m.events() if e["subject"] == "cat")
    r = h.correct_event(cat_event["id"], "dog", pipeline=pipe)
    assert r["wrong"] == "cat" and r["right"] == "dog" and r["camera_id"] == "living"
    evs = m.events()
    assert all(e["subject"] != "cat" and "cat" not in e["text"] for e in evs)
    # One consistent appeared/left story for the dog, not two arrivals
    seq = [k for k, s in subjects(m) if k in ("pet_appeared", "pet_left")]
    assert all(a != b for a, b in zip(seq, seq[1:])) and seq[0] == "pet_appeared"
    # Live state and tracker: no "cat" fact left behind, so no phantom "cat left" later
    assert all(f[1] != "cat" for f in m.load_state("living") if f[0] == "pet")
    assert all(f[1] != "cat" for f in pipe.tracker("living").confirmed if f[0] == "pet")
    n = len(m.events())
    feed(pipe, [S([("cat", "lying down")])] * 4, start=T0 + timedelta(hours=1))
    assert all(e["subject"] != "cat" for e in m.events()[n:])  # future "cat" on this camera is the dog
    assert h.corrections()[0]["camera"] == "Living room Reolink"


def test_nothing_was_there_removes_entries_and_ignores_it_on_that_camera_only():
    m, h, pipe = setup()
    m.add_camera("basement", "Basement Reolink", "basement")
    feed(pipe, [S(objects=[("phone", "shelf")])] * 3)
    feed(pipe, [S(objects=[("phone", "desk")])] * 3, cam="basement")
    ev = next(e for e in m.events() if e["camera_id"] == "living" and e["subject"] == "phone")
    r = h.correct_event(ev["id"], None, pipeline=pipe)
    assert r["right"] == "" and r["events"] == 1
    assert not [e for e in m.events() if e["camera_id"] == "living"]
    assert [e for e in m.events() if e["camera_id"] == "basement" and e["subject"] == "phone"]  # untouched
    feed(pipe, [S(objects=[("phone", "shelf")])] * 4, start=T0 + timedelta(hours=1))
    assert not [e for e in m.events() if e["camera_id"] == "living"]
    # and stopping the fix lets it through again
    h.delete_correction(h.corrections()[0]["id"])
    feed(pipe, [S(objects=[("phone", "shelf")])] * 3, start=T0 + timedelta(hours=2))
    assert [e for e in m.events() if e["camera_id"] == "living" and e["subject"] == "phone"]


def test_object_relabel_and_bad_requests():
    m, h, pipe = setup()
    feed(pipe, [S(objects=[("phone", "coffee table")]), S(objects=[("phone", "coffee table")]), S(people=1), S(people=1)])
    ev = next(e for e in m.events() if e["subject"] == "phone")
    h.correct_event(ev["id"], "TV remote", pipeline=pipe)
    assert [e["text"] for e in m.events() if e["kind"].startswith("object_")] == ["tv remote appeared on/at coffee table"]
    people = next(e for e in m.events() if e["kind"] == "arrived")
    with pytest.raises(ValueError):
        h.correct_event(people["id"], "dog")  # only pets and objects
    with pytest.raises(ValueError):
        h.correct_event(999, "dog")
    with pytest.raises(ValueError):
        h.correct_event(ev["id"], "tv remote")  # already that


def test_household_context_reaches_the_local_model(monkeypatch):
    import asyncio
    from vestibule import ingest
    from vestibule.vlm import SceneResult
    seen = {}

    async def fake_describe(image, *, provenance, config, prompt):
        seen["prompt"] = prompt
        return SceneResult(ok=True, scene=S([("cat", "resting")]))

    monkeypatch.setattr(ingest, "describe", fake_describe)
    m, h, pipe = setup({"pets": [{"kind": "dog"}], "cameras": {"living": {"in_view": "white sofa"}}})
    out = asyncio.run(pipe.process_frame("living", b"not-an-image"))
    assert "1 dog" in seen["prompt"] and "white sofa" in seen["prompt"] and seen["prompt"].startswith("You are the vision core")
    assert out.ok and out.scene.pets[0].kind == "dog"
