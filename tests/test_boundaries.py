import asyncio
import json
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

import vestibule.ask as ask_mod
import vestibule.ingest as ingest_mod
from vestibule.agent_api import AgentAPI
from vestibule.boundaries import DEFAULT_PROFILE, Boundaries, Rule
from vestibule.ingest import Pipeline
from vestibule.llm import LLMReply
from vestibule.memory import Memory
from vestibule.policy import Policy
from vestibule.scene import normalize

TZ = ZoneInfo("America/New_York")
NOW = datetime(2026, 11, 23, 20, 0, tzinfo=TZ).astimezone(timezone.utc)
ALL = ["presence", "activities", "pets", "objects", "food"]


def S(people=0, acts=(), objects=(), summary=""):
    return normalize({"summary": summary, "people": {"count": people, "activities": list(acts)},
                      "objects": [{"name": n, "location": l} for n, l in objects]})


def at(h, m=0):
    return datetime(2026, 11, 23, h, m, tzinfo=TZ)


@pytest.fixture
def home():
    m = Memory()
    m.add_camera("living", "Living room cam", "living room")
    m.add_camera("bedroom", "Bedroom cam", "bedroom")
    m.add_camera("kitchen", "Kitchen cam", "kitchen")
    b = Boundaries(m, TZ)          # default profile
    pipe = Pipeline(m, boundaries=b)
    pol = Policy(m)
    api = AgentAPI(m, pol, clock=lambda: NOW, tz=TZ, boundaries=b)
    g, _ = pol.add_grant("Hermes", kinds=ALL, detail="full", history_hours=24, now=NOW)

    def feed(cam, scene, start, n=3):
        for i in range(n):
            pipe.process_scene(cam, scene, start + timedelta(seconds=10 * i))
    return m, b, pipe, pol, api, g, feed


def test_default_profile_seeded_once_and_deleting_all_is_respected(home):
    m, b, *_ = home
    ids = [r.id for r in b.rules()]
    assert ids == [r.id for r in DEFAULT_PROFILE]
    on = {r.id for r in b.rules(enabled_only=True)}
    assert on == {"children", "valuables", "private-rooms"}
    for r in b.rules():
        b.delete(r.id)
    assert Boundaries(m, TZ).rules() == []   # not re-seeded behind the resident's back
    b.reset_defaults()
    assert len(b.rules()) == len(DEFAULT_PROFILE)
    guarantees = {r.id: r.guarantee for r in b.rules()}
    assert guarantees["children"] == "best_effort" and guarantees["private-rooms"] == "hard"


def test_validation(home):
    _, b, *_ = home
    for bad in [Rule("x", "faces", "share"), Rule("x", "topic", "share", True, {"topic": "pets"}),
                Rule("x", "quiet_hours", "share", True, {"start": "25:00", "end": "07:00"}),
                Rule("x", "empty_home", "record"), Rule("x", "words", "share", True, {"words": [" "]}),
                Rule("Bad ID", "rooms", "share", True, {"rooms": ["garage"]})]:
        with pytest.raises(ValueError):
            b.save(bad)


def test_children_rule_withholds_the_whole_scene_even_when_the_event_text_lost_the_word(home, monkeypatch):
    m, b, pipe, pol, api, g, feed = home
    # "holding a baby" canonicalizes to an activity without the word "baby"; the scene tag still catches it.
    feed("living", S(1, ["holding a baby"], summary="A woman holding a baby on the sofa"), at(18))
    feed("kitchen", S(1, ["cooking"]), at(18, 30))
    raw = [e["text"] for e in m.events()]
    assert any("holding" in t for t in raw) and not any("baby" in t for t in raw)
    shared = [e["what"] for e in api.recent_events(g, hours=12)["events"]]
    assert shared and all("holding" not in t for t in shared) and any("cooking" in t for t in shared)
    seen = {}

    async def fake(messages, config=None, client=None):
        seen["p"] = messages[-1]["content"]
        return LLMReply(True, "Someone is cooking [E1].", "fake", 0.1)

    monkeypatch.setattr(ask_mod, "chat", fake)
    r = asyncio.run(api.ask_home(g, "what happened this evening?"))
    assert r["ok"] and "holding" not in seen["p"] and "baby" not in json.dumps(r)
    # The agent is never told; the resident's audit log says what was withheld.
    log = pol.audit(limit=5)
    assert "withheld by house rules: children" in log[0]["reason"]


def test_valuables_hidden_but_ordinary_objects_still_found(home):
    m, b, pipe, pol, api, g, feed = home
    feed("living", S(objects=[("jewelry box", "on the shelf"), ("keys", "coffee table")]), at(19))
    assert api.where_is(g, "keys")["results"][0]["location"] == "coffee table"
    assert api.where_is(g, "jewelry")["found"] is False


def test_private_rooms_look_like_rooms_without_cameras(home):
    m, b, pipe, pol, api, g, feed = home
    feed("bedroom", S(1, ["sleeping"]), at(19))
    assert api.who_is_home(g, room="bedroom")["error"] == "No shared camera covers 'bedroom'."
    assert api.who_is_home(g, room="garage")["error"] == "No shared camera covers 'garage'."
    assert "bedroom" not in json.dumps(api.who_is_home(g))
    assert m.events()  # still recorded locally: it's a never-share rule, not never-record


def test_empty_home_rule_hides_presence_everywhere(home):
    m, b, pipe, pol, api, g, feed = home
    feed("living", S(1, ["reading"]), at(18))
    feed("living", S(0), at(18, 30), 4)
    b.save(Rule("empty-home", "empty_home", "share", True, {}))
    assert "whether anyone is home" in api.who_is_home(g)["error"]
    a = asyncio.run(api.ask_home(g, "is anyone home right now?"))
    assert a["answer"] == "Whether anyone is home isn't shared (a house rule)."
    kinds = {e["what"] for e in api.recent_events(g, hours=12)["events"]}
    assert not any("arrived" in k or "left" in k for k in kinds) and any("reading" in k for k in kinds)


def test_quiet_hours_share_rule(home):
    m, b, pipe, pol, api, g, feed = home
    feed("living", S(1, ["watching tv"]), at(19, 30))
    b.save(Rule("quiet-hours", "quiet_hours", "share", True, {"start": "19:00", "end": "07:00"}))
    assert api.recent_events(g, hours=12)["events"] == []
    assert api.who_is_home(g)["rooms"] == [r for r in api.who_is_home(g)["rooms"] if r["room"] != "living room"]


def test_never_record_topic_is_not_stored_at_all(home):
    m, b, pipe, pol, api, g, feed = home
    b.save(Rule("children", "topic", "record", True, {"topic": "children"}))
    out = pipe.process_scene("living", S(1, ["playing"], summary="a toddler playing with blocks"), at(18))
    assert out.blocked_by == "children" and m.events() == []
    assert m.db.execute("SELECT COUNT(*) FROM observations").fetchone()[0] == 0


def test_never_record_camera_never_reaches_the_model(home, monkeypatch):
    m, b, pipe, *_ = home
    b.save(Rule("no-bedroom", "rooms", "record", True, {"rooms": ["bedroom"]}))

    async def boom(*a, **k):
        raise AssertionError("the frame must not be sent to the model")

    monkeypatch.setattr(ingest_mod, "describe", boom)
    out = asyncio.run(pipe.process_frame("bedroom", b"\xff\xd8", at(18)))
    assert out.ok and out.blocked_by == "no-bedroom"


def test_custom_words_rule(home):
    m, b, pipe, pol, api, g, feed = home
    b.save(Rule("guitar", "words", "share", True, {"words": ["guitar"]}))
    feed("living", S(objects=[("guitar", "corner"), ("mug", "table")]), at(19))
    assert api.where_is(g, "guitar")["found"] is False and api.where_is(g, "mug")["found"] is True


def test_what_can_i_see_does_not_reveal_private_rooms(home):
    *_, api, g, feed = home
    rooms = api.what_can_i_see(g)["access"]["rooms"]
    assert rooms == ["kitchen", "living room"] and "bedroom" not in json.dumps(api.what_can_i_see(g))


def test_sensitivity_sticks_to_facts_so_follow_up_events_do_not_leak(home):
    m, b, pipe, pol, api, g, feed = home
    feed("living", S(1, ["holding a baby"], objects=[("bottle", "side table")], summary="feeding the baby"), at(18))
    feed("living", S(1, ["reading"]), at(18, 30), 7)   # an ordinary scene: "stopped holding", "bottle gone"
    raw = " | ".join(e["text"] for e in m.events())
    assert "stopped holding" in raw and "bottle no longer seen" in raw   # recorded locally...
    shared = " | ".join(e["what"] for e in api.recent_events(g, hours=12)["events"])
    assert "reading" in shared and "holding" not in shared and "bottle" not in shared   # ...never shared


def test_a_sensitive_moment_does_not_taint_a_later_unrelated_arrival(home):
    m, b, pipe, pol, api, g, feed = home
    feed("living", S(1, ["holding a baby"], summary="holding a baby"), at(10))
    feed("living", S(0), at(10, 20), 4)
    feed("living", S(1, ["working on a laptop"]), at(15, 40))
    shared = [e["what"] for e in api.recent_events(g, hours=12)["events"]]
    assert "1 person arrived" in shared and not any("holding" in t for t in shared)
