from datetime import datetime, timedelta, timezone

import pytest

from vestibule import plan
from vestibule.devices import Devices, device_name
from vestibule.memory import Memory

NOW = datetime(2026, 12, 20, 15, 0, tzinfo=timezone.utc)
ROOMS = ["living room", "kitchen", "porch", "bedroom", "office", "bathroom", "nursery", "garage", "dining room", "hallway", "basement", "gym"]


@pytest.mark.parametrize("n", range(1, 13))
def test_the_automatic_plan_is_one_house_with_no_gaps(n):
    p = plan.auto(ROOMS[:n])
    assert set(p["rooms"]) == set(ROOMS[:n])
    cells = [(x, y) for b in p["rooms"].values() for x in range(b["x"], b["x"] + b["w"]) for y in range(b["y"], b["y"] + b["h"])]
    assert len(cells) == len(set(cells)) == p["cols"] * p["rows"]            # no overlaps, no holes
    assert all(b["w"] >= 2 and b["h"] >= 2 for b in p["rooms"].values())
    door = p["rooms"][p["door"]["room"]]
    assert p["door"]["side"] == "right" and door["x"] + door["w"] == p["cols"]   # the door is on the outside wall
    plan.check(p)


def test_a_drawn_plan_is_checked_and_follows_the_cameras():
    ok = plan.check({"rooms": {"Kitchen": {"x": 0, "y": 0, "w": 6, "h": 4}, "stairs": {"x": 6, "y": 0, "w": 2, "h": 2}},
                     "door": {"room": "kitchen", "side": "left"}, "extra": ["stairs"]})
    assert ok["rooms"]["kitchen"]["w"] == 6 and ok["extra"] == ["stairs"]
    got = plan.current(ok, ["kitchen", "office"])
    assert set(got["rooms"]) == {"kitchen", "stairs", "office"} and got["custom"] and got["door"]["side"] == "left"
    plan.check(got)                                             # the room added since found a free spot
    assert set(plan.current(ok, ["office"])["rooms"]) == {"stairs", "office"} and plan.current(ok, ["office"])["door"]["room"] == "office"
    assert not plan.current(None, ["kitchen"])["custom"]
    for bad in ({"a": {"x": 0, "y": 0, "w": 6, "h": 4}, "b": {"x": 5, "y": 0, "w": 4, "h": 4}}, {"a": {"x": 9, "y": 0, "w": 6, "h": 4}},
                {"a": {"x": 0, "y": 0, "w": 1, "h": 4}}, {"a": {"x": 0}}):
        with pytest.raises(ValueError):
            plan.check({"rooms": bad})
    with pytest.raises(ValueError):
        plan.check({"rooms": {"a": {"x": 0, "y": 0, "w": 6, "h": 4}}, "door": {"room": "b", "side": "left"}})


def test_a_code_lets_one_device_in_once():
    d = Devices(Memory())
    code = d.new_code(now=NOW)
    tok = d.sign_in(code.lower().replace("-", " "), "Mozilla/5.0 (iPhone; CPU iPhone OS 19_0 like Mac OS X) Safari/605", now=NOW)
    assert tok and d.sign_in(code, now=NOW) is None              # single use
    assert d.check(tok, NOW) == 1 and d.check("nope", NOW) is None and d.check("", NOW) is None
    assert d.list()[0]["name"] == "iPhone, Safari" and tok not in str(d.list())
    late = d.new_code("Laptop", now=NOW)
    assert d.sign_in(late, now=NOW + timedelta(minutes=11)) is None
    assert d.check(tok, NOW + timedelta(days=80)) == 1 and d.check(tok, NOW + timedelta(days=160)) == 1    # used now and then
    assert d.check(tok, NOW + timedelta(days=300)) is None and d.list() == []                              # forgotten
    t2 = d.sign_in(d.new_code("Laptop", now=NOW), now=NOW)
    assert d.remove(d.check(t2, NOW)) and d.check(t2, NOW) is None


def test_guessing_codes_is_slowed_down():
    d = Devices(Memory())
    for _ in range(9):
        assert d.sign_in("WRONG-WRONG", now=NOW) is None
    good = d.new_code(now=NOW)
    d.sign_in("WRONG-WRONG", now=NOW)
    with pytest.raises(ValueError):
        d.sign_in(good, now=NOW)
    assert d.sign_in(d.new_code(now=NOW + timedelta(minutes=11)), now=NOW + timedelta(minutes=11))


def test_device_names():
    assert device_name("Mozilla/5.0 (Macintosh; Intel Mac OS X) AppleWebKit Chrome/140 Safari/537") == "Mac, Chrome"
    assert device_name("") == "Device"
