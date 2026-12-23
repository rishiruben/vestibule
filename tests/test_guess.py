"""What an agent could work out by itself: when nobody's home, from things that aren't about that.

The same made-up week as in test_answers.py: everyone is out from 8:30 to 5:30. It has 8 days, so 9 hours a
day is 72 hours."""
import json

import pytest
from test_answers import NOW, TZ, Home, t

from vestibule.boundaries import Rule
from vestibule.guess import Guesser
from vestibule.policy import Grant


@pytest.fixture
def home():
    h = Home()
    for d in range(-7, 1):
        h.day(d)
        for hh, mm in ((7, 5), (8, 15), (17, 35), (18, 40)):               # the keys are only ever moved by somebody
            if t(d, hh, mm) < NOW:
                h.ev("kitchen", t(d, hh, mm), "object_moved", "keys", before="counter", after="table")
        h.ev("kitchen", t(d, 7, 10), "food_appeared", "oatmeal")
        h.ev("living", t(d, 13), "sensor_changed", "Boiler", detail="")
    h.live()
    return h


def tells(h, kinds, detail="summary", pictures=(), **access):
    g = Grant("x", "x", [], set(), detail, 24, "2026-12-01T00:00:00Z", access=access or {"*": set(kinds)})
    return Guesser(h.m, h.b, NOW, TZ).run(g, pictures)


def test_moving_keys_give_away_when_everyone_is_out(home):
    g = tells(home, ["objects"])
    assert (g.state, g.days, g.out) == ("yes", 8, 8 * 9 * 60)
    assert g.told == g.out and g.wrong == 8 * 20                        # from 8:15 to 5:35: ten minutes too long on both sides
    assert g.text == "Nobody was in view for 72 hours in the last 8 days. From what it’s told, it could have worked out 72 of those, and been wrong for 3 hours."
    assert g.rows[-1] == {"date": "2026-12-20", "day": "Today", "bars": [[510, 1050]], "points": [], "upto": 1200, "told": [[495, 1055]]}
    assert g.stop == ["objects"] and g.signs[0]["words"] == "Things moved 32 times, and someone was in view every time." and g.signs[0]["without"]["text"] == "it couldn’t tell"


def test_what_happens_whether_or_not_anyone_is_there_says_nothing(home):
    assert tells(home, ["sensors"]).state == "no" and tells(home, ["plants"]).state == "no"       # the boiler runs at 1 pm, when nobody is home
    assert tells(home, []).state == "nothing" and tells(home, []).answer == "No"
    # Home-level access hears whether someone is home, and nothing else it was given.
    assert tells(home, ["objects", "pets"], detail="aggregate").state == "no"


def test_telling_it_who_is_there_is_telling_it(home):
    g = tells(home, ["presence", "objects"])
    assert g.state == "knows" and g.answer == "Yes" and g.text.startswith("You share who’s there with it.") and g.told == g.out
    [who] = [s for s in g.signs if s["kind"] == "presence"]
    assert who["without"]["state"] == "yes"                              # the keys would still give it away
    assert tells(home, ["presence"], detail="aggregate").state == "knows"


def test_more_access_never_means_knowing_less(home):
    kinds, seen = ["sensors", "pets", "food", "objects", "activities", "presence"], []
    for n in range(1, len(kinds) + 1):
        g = tells(home, kinds[:n])
        seen.append(g.told - 2 * g.wrong)
    assert seen == sorted(seen)


def test_the_house_rules_and_the_rooms_count(home):
    assert tells(home, (), porch={"objects"}).state == "no"              # nothing ever moves there
    home.b.save(Rule("private-rooms", "rooms", "share", True, {"rooms": ["kitchen"]}))
    assert tells(home, ["objects"]).state == "no"
    home.b.save(Rule("private-rooms", "rooms", "share", True, {"rooms": ["bedroom"]}))
    home.b.save(Rule("empty-home", "empty_home", "share", True, {}))      # "whether anyone is home" is kept from everyone...
    assert tells(home, ["presence", "activities"]).state == "no"
    assert tells(home, ["presence", "objects"]).state == "yes"            # ...and the keys still tell


def test_similar_days_tell_more_than_a_long_silence(home):
    """At a desk from 9 to 5 on some days: just as quiet, but the laptop comes out first. Someone who knows the home isn't fooled."""
    m = home.m
    for d in (-6, -4, -2):
        m.db.execute("DELETE FROM events WHERE ts BETWEEN ? AND ?", tuple(x.astimezone(NOW.tzinfo).strftime("%Y-%m-%dT%H:%M:%SZ") for x in (t(d, 8, 21), t(d, 17, 33))))
        home.visit("bedroom", t(d, 8, 20), t(d, 17, 30), 1, "working")
        home.ev("porch", t(d, 8, 40), "object_appeared", "laptop", detail="table", after="table")
    g = tells(home, ["objects"])
    assert g.state == "yes" and g.out == 5 * 9 * 60 and g.told == g.out and g.wrong < 120
    assert [bool(r["told"]) for r in g.rows] == [True, False, True, False, True, False, True, True]


def test_too_little_to_go_by(home):
    h = Home(); h.day(-1); h.day(0); h.live()
    assert tells(h, ["pets"]).state == "early" and tells(Home(), ["pets"]).state == "early"


def test_no_agent_ever_hears_of_it(home):
    g, _ = home.pol.add_grant("Pets", kinds=["pets", "objects"], detail="full", now=NOW)
    said = [home.api.what_can_i_see(g), home.api.recent_events(g, hours=24), home.agent("What happened today?", g), home.agent("Is anyone home?", g)]
    assert not any("work out" in json.dumps(x) or "could tell" in json.dumps(x) for x in said)
